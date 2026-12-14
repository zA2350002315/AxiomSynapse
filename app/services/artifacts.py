"""产物登记册（Artifact Registry）—— 对话交付物的结构化索引。

捕获图片 / 落盘文件 / 代码类产物，供前端「产物」tab 分类浏览与检索。
持久化：SQLite（synapse_artifacts.db），单文件、零第三方依赖、线程安全
（每次操作独立连接，避免跨线程共享连接）。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

# 统一经 app.storage 解析：SA_ARTIFACTS_DB 覆盖 > config.storage.artifacts_db > data/artifacts.db
from app.infra.storage import db_path as _db_path, connect as _storage_connect, ensure_schema

DB_PATH = _db_path("artifacts")
# 统一产物存放目录：所有交付物副本都归集到这里（原件保留，删除只删副本）。
# 结构：artifacts/<kind>/<YYYY-MM-DD>/<thread_id>__<name>
ARTIFACTS_ROOT = DB_PATH.parent / "artifacts"
_LOCK = threading.Lock()

# 类型大类（稳定 code -> 中文展示标签）
_TYPE_LABELS = {"image": "图片", "file": "文档", "code": "代码", "app": "应用", "text": "其他"}
_VALID_TYPES = set(_TYPE_LABELS)


_ARTIFACTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    thread_id TEXT,
    type TEXT,
    name TEXT,
    uri TEXT,
    created_at REAL,
    source TEXT,
    agent TEXT,
    meta TEXT
);
"""


def _connect() -> sqlite3.Connection:
    c = _storage_connect(DB_PATH)
    ensure_schema(c, "artifacts", [_ARTIFACTS_SCHEMA])
    return c


def add(thread_id, type, name, uri="", *, source="", agent="", meta=None) -> str:
    """登记一条产物，返回 id。type 非法时归为 text。"""
    if type not in _VALID_TYPES:
        type = "text"
    # 2026-09-04 去重：同线程同类型的 image 重复登记（双通道 _pub+extract 对
    # 同一段文本各扫一遍）直接跳过——产物面板不再出现重复图
    with _LOCK:
        c = _connect()
        try:
            if type == "image" and uri:
                dup = c.execute(
                    "SELECT id FROM artifacts WHERE thread_id=? AND type='image'"
                    " AND uri=? LIMIT 1", (thread_id, uri)).fetchone()
                if dup:
                    return dup[0]
            aid = uuid.uuid4().hex
            c.execute(
                "INSERT INTO artifacts VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    aid,
                    thread_id,
                    type,
                    name,
                    uri,
                    time.time(),
                    source,
                    agent,
                    json.dumps(meta or {}, ensure_ascii=False),
                ),
            )
            c.commit()
        finally:
            c.close()
    return aid


def list_artifacts(type=None, thread_id=None, q=None, limit=500):
    sql = "SELECT id,thread_id,type,name,uri,created_at,source,agent,meta FROM artifacts WHERE 1=1"
    args: list = []
    if type:
        sql += " AND type=?"; args.append(type)
    if thread_id:
        sql += " AND thread_id=?"; args.append(thread_id)
    if q:
        like = f"%{q}%"
        sql += " AND (name LIKE ? OR uri LIKE ? OR source LIKE ?)"
        args += [like, like, like]
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    with _LOCK:
        c = _connect()
        try:
            rows = c.execute(sql, args).fetchall()
        finally:
            c.close()
    out = []
    for r in rows:
        out.append(_row(r))
    # 与磁盘对账：本地文件已删除的产物不再展示（远端 URL / 内联代码除外）
    out = [a for a in out if _artifact_present(a)]
    return out


def categories(type=None, thread_id=None, q=None):
    """按类型聚合计数。参数与 list_artifacts 一致（type/thread_id/q），
    以便列表接口的分类计数随同一筛选生效（如仅当前会话时只数当前会话）。

    直接复用 list_artifacts 的结果做聚合，确保与列表口径一致
    （同样剔除磁盘已删除的产物）。"""
    items = list_artifacts(type=type, thread_id=thread_id, q=q)
    counts: dict = {}
    for it in items:
        counts[it["type"]] = counts.get(it["type"], 0) + 1
    return [{"type": t, "label": _TYPE_LABELS.get(t, "其他"), "count": n} for t, n in counts.items()]


def get(aid):
    with _LOCK:
        c = _connect()
        try:
            r = c.execute(
                "SELECT id,thread_id,type,name,uri,created_at,source,agent,meta FROM artifacts WHERE id=?",
                (aid,),
            ).fetchone()
        finally:
            c.close()
    return _row(r) if r else None


def delete(aid):
    with _LOCK:
        c = _connect()
        try:
            c.execute("DELETE FROM artifacts WHERE id=?", (aid,))
            c.commit()
        finally:
            c.close()


_CODE_EXT = {"python": "py", "javascript": "js", "typescript": "ts", "bash": "sh",
             "shell": "sh", "yaml": "yml", "golang": "go", "c++": "cpp", "csharp": "cs"}


def stage_code_text(code: str, thread_id: str, lang: str, first_line: str, seq: int) -> "str | None":
    """把代码片段产物落盘为实体文件（code 产物可下载，不再只存 DB snippet）。

    写入 ARTIFACTS_ROOT/code/<日期>/<thread_id>__<seq>_<safe>.<ext>，
    返回 /artifacts/... relative web 路径；写盘失败返回 None（调用方回退 uri=""）。
    """
    import re as _re

    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    ext = _re.sub(r"[^a-z0-9]", "", _CODE_EXT.get(lang.lower(), lang.lower()))[:8] or "txt"
    safe = _re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", first_line)[:40].strip("._") or f"snippet{seq}"
    from app.infra.safe_paths import child_path
    try:
        dest_dir = child_path(ARTIFACTS_ROOT, "code", day)
        dest = child_path(dest_dir, f"{thread_id}__{seq:02d}_{safe}.{ext}")
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest.write_text(code, encoding="utf-8")
    except (OSError, ValueError):
        return None
    return "/artifacts/code/" + day + "/" + dest.name


def stage_deliverable(src, thread_id, name=None, kind="file", day=None) -> "str | None":
    """把交付物 src 复制一份到统一产物目录，返回可供前端 / 下载使用的
    relative web 路径 /artifacts/<kind>/<date>/<thread_id>__<name>；原件保留。

    - src 不存在或非文件 -> 返回 None（调用方回退用原 uri）。
    - 副本落盘到 ARTIFACTS_ROOT/<kind>/<date>/，前缀 thread_id 防跨会话/同名碰撞；
      同日同会话同名则追加文件 size 区分。
    - day 可覆盖（迁移存量时用原创建日期），默认当前 UTC 日期。
    """
    srcp = Path(src)
    if not srcp.exists() or not srcp.is_file():
        return None
    if day is None:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    from app.infra.safe_paths import child_path
    try:
        dest_dir = child_path(ARTIFACTS_ROOT, kind, day)
        child_path(dest_dir, f"{thread_id}__placeholder")
    except ValueError:
        return None
    dest_dir.mkdir(parents=True, exist_ok=True)
    fname = name or srcp.name
    safe = fname.replace("\\", "_").replace("/", "_")
    dest = child_path(dest_dir, f"{thread_id}__{safe}")
    if dest.exists():
        dest = child_path(dest_dir, f"{thread_id}__{srcp.stat().st_size}__{safe}")
    shutil.copy2(srcp, dest)
    return "/artifacts/" + kind + "/" + day + "/" + dest.name


def resolve_staged_path(uri: str) -> "Path | None":
    """把登记在 artifacts 表的 uri 解析为 ARTIFACTS_ROOT 下的本地绝对路径。
    支持三种 uri 形式：
      - /artifacts/<kind>/<date>/<file>  （新统一 relative web 路径）
      - 指向 ARTIFACTS_ROOT 内的绝对路径（兼容）
      - 其它（远程 URL / 项目内旧路径）-> 返回 None，交由调用方按原逻辑处理
    """
    if not uri:
        return None
    from urllib.parse import urlparse
    p = urlparse(uri)
    if p.scheme in ("http", "https"):
        return None
    rel = uri[len("/artifacts/"):] if uri.startswith("/artifacts/") else None
    if rel is not None:
        cand = (ARTIFACTS_ROOT / rel).resolve()
    else:
        cand = Path(uri).resolve() if Path(uri).is_absolute() else (ARTIFACTS_ROOT / uri).resolve()
    root = ARTIFACTS_ROOT.resolve()
    if cand == root or root in cand.parents:
        return cand
    return None


def _row(r):
    return {
        "id": r[0],
        "thread_id": r[1],
        "type": r[2],
        "name": r[3],
        "uri": r[4],
        "created_at": r[5],
        "source": r[6],
        "agent": r[7],
        "meta": json.loads(r[8] or "{}"),
        "type_label": _TYPE_LABELS.get(r[2], "其他"),
    }


def _artifact_present(art: dict) -> bool:
    """判断产物在磁盘上是否仍可见，供列表/分类对账时剔除已删除项。

    - code 且无 uri（旧内联片段，无磁盘文件） -> 始终视为存在；
    - code 且有 uri（落盘版） -> 与其他类型一致按磁盘文件判定；
    - 远端 URL（http/https）-> 无法本地校验，保留；
    - 落在统一产物目录 artifacts/ 内 -> 按副本文件是否存在判定；
    - 其它本地路径 -> 直接校验文件是否存在。
    """
    # 内联型产物（code 旧片段 / app 完整 HTML）：uri 为空但内容在 meta 里，始终视为存在
    if art.get("type") in ("code", "app") and not (art.get("uri") or ""):
        return True
    uri = art.get("uri") or ""
    if not uri:
        return False
    from urllib.parse import urlparse
    if urlparse(uri).scheme in ("http", "https"):
        return True
    ap = resolve_staged_path(uri)
    if ap is not None:
        return ap.is_file()
    # 越出 artifacts/ 的本地绝对/相对路径（应极少）：直接校验
    p = Path(uri)
    if not p.is_absolute():
        p = DB_PATH.parent / uri
    return p.exists()


def prune_missing() -> int:
    """删除磁盘上已不存在的产物登记项（清理孤儿记录）。返回删除条数。

    仅删登记记录；对 `/artifacts/` 内的副本不做二次删除（删除由 handle_delete 负责）。
    """
    with _LOCK:
        c = _connect()
        try:
            rows = c.execute("SELECT id, type, uri FROM artifacts").fetchall()
        finally:
            c.close()
    removed = 0
    for aid, atype, uri in rows:
        if not _artifact_present({"type": atype, "uri": uri}):
            delete(aid)
            removed += 1
    return removed
