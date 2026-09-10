"""服务端聊天历史存储（按 thread_id）。

前端把每个会话的完整消息数组回写至此，使聊天历史不再依赖浏览器 localStorage——
任意窗口 / 访问地址 / 刷新 / 清缓存都还在。

存储：项目根 ``chat_history.json``，原子写（临时文件 + os.replace），进程内锁并发安全。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
import logging

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
# SA_HISTORY_FILE（体验副本/隔离实例用）：不设则默认项目根，避免双实例互写串台
HISTORY_FILE = Path(os.environ.get("SA_HISTORY_FILE") or (ROOT / "chat_history.json"))
_LOCK = threading.Lock()


def _load() -> Optional[Dict[str, Any]]:
    """读历史。返回 None 表示「不可信」——此时调用方必须拒绝覆盖写。

    2026-09-06 修复：原实现在文件解析失败（半写/断电/编码损坏）时静默回落
    ``{"threads": {}}``，随后任意一次 save_thread 都会以这份空数据覆盖原文件，
    导致**全部**会话历史不可逆丢失。现改为：先备份损坏文件再以空历史启动；
    备份也失败则返回 None，宁可暂停写入也不能抹掉数据。
    """
    if not HISTORY_FILE.exists():
        return {"threads": {}}
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "threads" in data:
            return data
    except Exception:  # noqa: BLE001 - 损坏走下方备份分支
        pass
    try:
        _bak = HISTORY_FILE.with_name(f"{HISTORY_FILE.name}.corrupt-{int(time.time())}")
        HISTORY_FILE.replace(_bak)
        logger.info(f"[history] 聊天历史解析失败，原文件已备份为 {_bak.name}，本次以空历史启动",
              flush=True)
        return {"threads": {}}
    except Exception:  # noqa: BLE001 - 备份失败：拒绝以空数据覆盖原文件
        logger.info("[history] 聊天历史解析失败且备份失败：拒绝覆盖写（原文件保留待人工处理）",
              flush=True)
        return None


def _save(data: Dict[str, Any]) -> None:
    tmp = HISTORY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, HISTORY_FILE)


def list_threads() -> Dict[str, Any]:
    with _LOCK:
        return (_load() or {}).get("threads", {})


def get_thread(tid: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        return (_load() or {}).get("threads", {}).get(tid)


def save_thread(tid: str, title: str, ts: int, messages: List[Any]) -> None:
    with _LOCK:
        data = _load()
        if data is None:
            return  # 历史不可信：拒绝覆盖写，宁可不保存也不抹掉全部会话
        threads = data.setdefault("threads", {})
        threads[tid] = {"title": title, "ts": ts, "messages": messages}
        _save(data)


def delete_thread(tid: str) -> None:
    with _LOCK:
        data = _load()
        if data is None:
            return  # 同上：不可信状态下不落盘
        threads = data.get("threads", {})
        if tid in threads:
            del threads[tid]
            _save(data)
