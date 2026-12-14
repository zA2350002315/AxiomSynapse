"""服务端聊天历史存储（按 thread_id）。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4
import logging

logger = logging.getLogger(__name__)

from app.app_paths import WRITABLE_DIR as ROOT
HISTORY_FILE = Path(os.environ.get("SA_HISTORY_FILE") or (ROOT / "chat_history.json"))
HISTORY_DIR = Path(
    os.environ.get("SA_HISTORY_DIR")
    or (HISTORY_FILE.parent / f"{HISTORY_FILE.stem}.d")
)
INDEX_FILE = HISTORY_DIR / "index.json"
SHARDS_DIR = HISTORY_DIR / "threads"

_LOCK = threading.Lock()
_migrated = False

_SAFE_TID = re.compile(r"[A-Za-z0-9._-]{1,128}$")

def _shard_path(tid: str) -> Path:
    """tid → 分片路径。非法字符（防路径穿越）回退 sha1 文件名。"""
    if _SAFE_TID.match(tid):
        name = f"{tid}.json"
    else:
        name = "x_" + hashlib.sha1(tid.encode("utf-8")).hexdigest() + ".json"
    return SHARDS_DIR / name

def _atomic_write(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)

def _read_json(path: Path) -> Optional[Any]:
    """读 JSON；不存在返回 MISSING；损坏把文件备份为 *.corrupt-<ts> 后返回 None。"""
    if not path.exists():
        return MISSING
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 损坏走备份分支
        try:
            bak = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
            path.replace(bak)
            logger.warning("[history] %s 解析失败，已备份为 %s", path.name, bak.name)
        except Exception:  # noqa: BLE001 - 备份失败不阻塞，保留原文件待人工处理
            logger.warning("[history] %s 解析失败且备份失败", path.name)
        return None

class _Missing:
    """哨兵：文件不存在（区别于损坏 None）。"""

MISSING = _Missing()

def _backup_legacy(path: Path) -> None:
    try:
        bak = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
        path.replace(bak)
        logger.info(f"[history] 旧版历史 {path.name} 解析失败，已备份为 {bak.name}，以空历史启动")
    except Exception:  # noqa: BLE001
        logger.info("[history] 旧版历史解析失败且备份失败：保留原文件待人工处理")

def _write_index(threads_meta: Dict[str, Dict[str, Any]]) -> None:
    _atomic_write(INDEX_FILE, {"version": 2, "threads": threads_meta})

def _read_index() -> Dict[str, Dict[str, Any]]:
    """读索引；损坏则备份后**从分片重建**（元数据可恢复，不丢会话）。"""
    raw = _read_json(INDEX_FILE)
    if isinstance(raw, dict) and isinstance(raw.get("threads"), dict) and raw["threads"]:
        return raw["threads"]
    if raw is None:
        logger.warning("[history] index.json 不可读，从分片重建索引")
    rebuilt: Dict[str, Dict[str, Any]] = {}
    if SHARDS_DIR.exists():
        for p in SHARDS_DIR.glob("*.json"):
            data = _read_json(p)
            if not isinstance(data, dict):
                continue
            if data.get("delete_token"):
                rebuilt[data.get("id", p.stem)] = {"deleted": True}
            elif "messages" in data:
                tid = data.get("id", p.stem)
                rebuilt[tid] = {"title": data.get("title", "新会话"), "ts": int(data.get("ts") or 0)}
    _write_index(rebuilt)
    return rebuilt

def _ensure_migrated() -> None:
    """首次访问时初始化分片目录并把旧版单文件迁移一次（调用方须持 _LOCK）。"""
    global _migrated
    if _migrated:
        return
    SHARDS_DIR.mkdir(parents=True, exist_ok=True)
    if _read_json(INDEX_FILE) is not MISSING:
        _migrated = True
        return
    if any(SHARDS_DIR.glob("*.json")):
        _read_index()
        _migrated = True
        return
    meta: Dict[str, Dict[str, Any]] = {}
    legacy = MISSING
    if HISTORY_FILE.exists():
        try:
            legacy = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - 与旧版 _load 同策略：备份后空启动
            legacy = None
            _backup_legacy(HISTORY_FILE)
    if isinstance(legacy, dict) and isinstance(legacy.get("threads"), dict):
        for tid, rec in legacy["threads"].items():
            if not isinstance(rec, dict):
                continue
            rec = {"title": rec.get("title", "新会话"),
                   "ts": int(rec.get("ts") or 0),
                   "messages": rec.get("messages", [])}
            try:
                _atomic_write(_shard_path(str(tid)), rec)
                meta[str(tid)] = {"title": rec["title"], "ts": rec["ts"]}
            except Exception:  # noqa: BLE001 - 单条迁移失败不阻断其余
                logger.exception("[history] 迁移会话 %s 失败", tid)
        try:
            bak = HISTORY_FILE.with_name(
                f"{HISTORY_FILE.name}.premigrate-{int(time.time())}")
            HISTORY_FILE.replace(bak)
            logger.info("[history] 旧版单文件已迁移为 %d 个分片，原文件留存为 %s",
                        len(meta), bak.name)
        except Exception:  # noqa: BLE001 - 留存失败不影响分片已就位
            logger.warning("[history] 分片迁移完成，但旧文件改名留存失败")
    _write_index(meta)
    _migrated = True

def _thread_view(raw: Dict[str, Any], meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    meta = meta or {}
    return {"title": raw.get("title", meta.get("title", "新会话")),
            "ts": int(raw.get("ts") or meta.get("ts") or 0),
            "messages": raw["messages"]}

def _update_thread_index(tid: str, entry: Dict[str, Any]) -> None:
    index = _read_index()
    if index.get(tid) != entry:
        index[tid] = entry
        _write_index(index)

def list_session_history() -> tuple[Dict[str, Any], List[str]]:
    """Read active conversations and confirmed deletions from one snapshot."""
    with _LOCK:
        _ensure_migrated()
        index = _read_index()
        n_before = len(index)
        out: Dict[str, Any] = {}
        deleted = []
        for tid, meta in list(index.items()):
            raw = _read_json(_shard_path(tid))
            if isinstance(raw, dict) and raw.get("delete_token"):
                deleted.append(tid)
            elif isinstance(raw, dict) and "messages" in raw:
                out[tid] = _thread_view(raw, meta)
            else:
                index.pop(tid, None)
        if len(index) != n_before:
            _write_index(index)
        return out, deleted

def list_threads() -> Dict[str, Any]:
    """返回全部活动会话 ``{tid: {title, ts, messages}}``。"""
    return list_session_history()[0]

def get_thread(tid: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        _ensure_migrated()
        raw = _read_json(_shard_path(tid))
        if isinstance(raw, dict) and "messages" in raw:
            return _thread_view(raw)
        return None

def _repair_app_fences(messages: List[Any]) -> bool:
    """保存前自愈：把未闭合的 ```app 截断块用产物库里的完整 HTML 补全。"""
    import sqlite3
    db = ROOT / "data" / "artifacts.db"
    if not db.exists():
        return False
    fence = chr(96) * 3
    try:
        conn = sqlite3.connect(str(db))
        pool: Dict[str, str] = {}
        for name, meta in conn.execute("select name,meta from artifacts where type='app'"):
            try:
                m = json.loads(meta)
            except Exception:  # noqa: BLE001
                continue
            html = m.get("html")
            if isinstance(html, str):
                pool[m.get("title", name)] = html
        conn.close()
    except Exception:  # noqa: BLE001
        return False
    if not pool:
        return False
    changed = False
    for m in messages:
        c = m.get("content") if isinstance(m, dict) else None
        if not (isinstance(c, str) and c.startswith(fence + "app")):
            continue
        if c.rstrip().endswith(fence):
            continue
        tm = re.search(r"<title[^>]*>([^<]+)</title>", c, re.I)
        title = tm.group(1).strip() if tm else None
        html = pool.get(title)
        if not html:
            continue
        m["content"] = f"{fence}app\n{html}\n{fence}"
        changed = True
    return changed

def save_thread(tid: str, title: str, ts: int, messages: List[Any], *,
                restore_token: Optional[str] = None) -> Dict[str, Any]:
    with _LOCK:
        _ensure_migrated()
        path = _shard_path(tid)
        current = _read_json(path)
        restored_from = None
        if isinstance(current, dict):
            if current.get("delete_token"):
                if restore_token != current["delete_token"]:
                    return {"status": "deleted"}
                restored_from = restore_token
            else:
                restored_from = current.get("restored_from")
                if "messages" in current:
                    existing = _thread_view(current)
                    if (restore_token and restore_token != restored_from) or ts < existing["ts"]:
                        return {"status": "stale", "thread": existing}
                    if ts == existing["ts"]:
                        if title == existing["title"] and messages == existing["messages"]:
                            _update_thread_index(tid, {"title": title, "ts": ts})
                            return {"status": "saved"}
                        return {"status": "stale", "thread": existing}
        elif restore_token:
            return {"status": "deleted"}
        try:
            _repair_app_fences(messages)
        except Exception:  # noqa: BLE001
            pass
        rec = {"id": tid, "title": title, "ts": ts, "messages": messages}
        if restored_from:
            rec["restored_from"] = restored_from
        _atomic_write(path, rec)
        _update_thread_index(tid, {"title": title, "ts": ts})
        return {"status": "saved"}

def clear_thread_messages(tid: str) -> None:
    with _LOCK:
        _ensure_migrated()
        path = _shard_path(tid)
        current = _read_json(path)
        if not isinstance(current, dict) or "messages" not in current:
            return
        current["messages"] = []
        current["ts"] = max(int(time.time() * 1000), int(current.get("ts") or 0) + 1)
        _atomic_write(path, current)
        _update_thread_index(tid, {"title": current.get("title", "新会话"), "ts": current["ts"]})

def delete_thread(tid: str) -> str:
    with _LOCK:
        _ensure_migrated()
        path = _shard_path(tid)
        current = _read_json(path)
        token = current.get("delete_token") if isinstance(current, dict) else None
        if not token:
            token = uuid4().hex
            _atomic_write(path, {"id": tid, "delete_token": token})
        _update_thread_index(tid, {"deleted": True})
        return token
