"""产物登记册（Artifact Registry）—— 对话交付物的结构化索引。"""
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

from app.infra.storage import db_path as _db_path, connect as _storage_connect, ensure_schema

DB_PATH = _db_path("artifacts")
ARTIFACTS_ROOT = DB_PATH.parent / "artifacts"
_LOCK = threading.Lock()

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
    out = [a for a in out if _artifact_present(a)]
    return out

def categories(type=None, thread_id=None, q=None):
    """按类型聚合计数。参数与 list_artifacts 一致（type/thread_id/q），"""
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
    """把代码片段产物落盘为实体文件（code 产物可下载，不再只存 DB snippet）。"""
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
    """把交付物 src 复制一份到统一产物目录，返回可供前端 / 下载使用的"""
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
    """把登记在 artifacts 表的 uri 解析为 ARTIFACTS_ROOT 下的本地绝对路径。"""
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
    """判断产物在磁盘上是否仍可见，供列表/分类对账时剔除已删除项。"""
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
    p = Path(uri)
    if not p.is_absolute():
        p = DB_PATH.parent / uri
    return p.exists()

def prune_missing() -> int:
    """删除磁盘上已不存在的产物登记项（清理孤儿记录）。返回删除条数。"""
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
