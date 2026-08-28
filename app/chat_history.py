"""服务端聊天历史存储（按 thread_id）。

前端把每个会话的完整消息数组回写至此，使聊天历史不再依赖浏览器 localStorage——
任意窗口 / 访问地址 / 刷新 / 清缓存都还在。

存储：项目根 ``chat_history.json``，原子写（临时文件 + os.replace），进程内锁并发安全。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
# SA_HISTORY_FILE（体验副本/隔离实例用）：不设则默认项目根，避免双实例互写串台
HISTORY_FILE = Path(os.environ.get("SA_HISTORY_FILE") or (ROOT / "chat_history.json"))
_LOCK = threading.Lock()


def _load() -> Dict[str, Any]:
    if HISTORY_FILE.exists():
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "threads" in data:
                return data
        except Exception:  # noqa: BLE001 - 损坏则回退空
            pass
    return {"threads": {}}


def _save(data: Dict[str, Any]) -> None:
    tmp = HISTORY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, HISTORY_FILE)


def list_threads() -> Dict[str, Any]:
    with _LOCK:
        return _load().get("threads", {})


def get_thread(tid: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        return _load().get("threads", {}).get(tid)


def save_thread(tid: str, title: str, ts: int, messages: List[Any]) -> None:
    with _LOCK:
        data = _load()
        threads = data.setdefault("threads", {})
        threads[tid] = {"title": title, "ts": ts, "messages": messages}
        _save(data)


def delete_thread(tid: str) -> None:
    with _LOCK:
        data = _load()
        threads = data.get("threads", {})
        if tid in threads:
            del threads[tid]
            _save(data)
