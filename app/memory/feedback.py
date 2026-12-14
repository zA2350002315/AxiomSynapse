"""消息级用户反馈（点赞/点踩）：落库 + 学习闭环。

存储：feedback.jsonl 追加式 JSONL（每行一条，损坏行容忍跳过）；内存只保留
``(thread_id, msg_index)`` 的最新裁决供计数/查询。文件走 SA_FEEDBACK_DB 环境变量
可覆盖（测试隔离用），默认落项目根并加入 .gitignore。

学习闭环：已于 2026-09-03 随突触图/教训库整体砍除——点赞点踩仅落库统计，
不再驱动任何归因/降权/沉淀（单次反馈不具普适性，自动闭环即毒回路）。
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional

from app.infra.storage import db_path as _db_path

# 统一经 app.storage 解析：SA_FEEDBACK_DB 覆盖 > config.storage.feedback_db > data/feedback.jsonl
_FILE = str(_db_path("feedback"))
_LOCK = threading.RLock()
_LATEST: Dict[str, Dict[str, Any]] = {}  # "tid|idx" -> 最新裁决条目
_LOADED = False


def _load() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    try:
        with open(_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue  # 损坏行容忍：跳过
                _LATEST[f"{e.get('thread_id')}|{e.get('msg_index')}"] = e
    except FileNotFoundError:
        pass
    except Exception as e:
            import logging
            logging.getLogger(__name__).warning("操作失败: %s", e)  # 读失败降级为空表（不阻塞反馈写入）


def _append(e: Dict[str, Any]) -> None:
    with open(_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")


def record(thread_id: str, msg_index: int, verdict: str,
           content: str = "", model: str = "") -> Dict[str, Any]:
    """落一条反馈（同 thread+index 重复反馈=改判，最新裁决覆盖计数）。"""
    e = {
        "thread_id": str(thread_id),
        "msg_index": int(msg_index),
        "verdict": verdict,
        "content": str(content or "")[:500],
        "model": str(model or ""),
        "ts": int(time.time()),
    }
    with _LOCK:
        _load()
        _LATEST[f"{e['thread_id']}|{e['msg_index']}"] = e
        _append(e)
    return e


def counts() -> Dict[str, int]:
    with _LOCK:
        _load()
        up = sum(1 for e in _LATEST.values() if e.get("verdict") == "up")
        down = sum(1 for e in _LATEST.values() if e.get("verdict") == "down")
    return {"up": up, "down": down}


def recent(limit: int = 50) -> List[Dict[str, Any]]:
    with _LOCK:
        _load()
        es = sorted(_LATEST.values(), key=lambda x: x.get("ts", 0), reverse=True)
    return es[: max(1, int(limit))]


def apply_learning(verdict: str, messages: List[Dict[str, Any]],
                   thread_id: str = "", memory: Optional[Any] = None) -> Dict[str, Any]:
    """兼容占位：突触学习层已于 2026-09-03 随突触图整体砍除，反馈仅落库统计。"""
    return {"verdict": verdict, "attributed": False, "edges": []}
