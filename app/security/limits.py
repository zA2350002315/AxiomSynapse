"""进程内请求限流和每日模型用量上限。"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Optional

from app.config import get_config

logger = logging.getLogger(__name__)

_RATE_LOCK = threading.Lock()
_RATE_WINDOWS: OrderedDict[str, tuple[int, int]] = OrderedDict()
_RATE_WINDOW_MAX = 10000

_MODEL_GATE_LOCK = threading.Lock()
_MODEL_GATE: Optional[threading.BoundedSemaphore] = None


def allow_request(key: str, limit: int) -> bool:
    """Apply a bounded, per-key fixed-minute request window."""
    if limit <= 0:
        return True
    now_window = int(time.time() // 60)
    with _RATE_LOCK:
        current = _RATE_WINDOWS.get(key)
        if current is None or current[0] != now_window:
            current = (now_window, 0)
        if current[1] >= limit:
            _RATE_WINDOWS[key] = current
            _RATE_WINDOWS.move_to_end(key)
            return False
        _RATE_WINDOWS[key] = (now_window, current[1] + 1)
        _RATE_WINDOWS.move_to_end(key)
        while len(_RATE_WINDOWS) > _RATE_WINDOW_MAX:
            _RATE_WINDOWS.popitem(last=False)
        return True


def acquire_model_slot() -> Optional[bool]:
    """Return None when unlimited, False when full, and True when acquired."""
    global _MODEL_GATE
    limit = int(get_config().security.max_concurrent_llm_requests)
    if limit <= 0:
        return None
    with _MODEL_GATE_LOCK:
        if _MODEL_GATE is None:
            _MODEL_GATE = threading.BoundedSemaphore(limit)
        gate = _MODEL_GATE
    return gate.acquire(blocking=False)


def release_model_slot() -> None:
    if _MODEL_GATE is not None:
        _MODEL_GATE.release()


def _usage_db() -> sqlite3.Connection:
    from app.storage import connect, db_path

    conn = connect(db_path("ledger"))
    conn.execute(
        """CREATE TABLE IF NOT EXISTS daily_token_usage (
            usage_date TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            blocked INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (usage_date, owner_id)
        )"""
    )
    conn.commit()
    return conn


def check_daily_token_limit(owner_id: str) -> None:
    """Reject the next model call once actual daily usage reaches the limit."""
    limit = int(get_config().security.daily_token_limit)
    if limit <= 0:
        return
    day = datetime.now(timezone.utc).date().isoformat()
    try:
        with closing(_usage_db()) as conn:
            row = conn.execute(
                "SELECT total_tokens, blocked FROM daily_token_usage "
                "WHERE usage_date=? AND owner_id=?", (day, owner_id)
            ).fetchone()
    except Exception as exc:  # fail closed if accounting is unavailable
        logger.error("[limits] cannot read daily token usage: %s", exc)
        raise DailyTokenLimitExceeded("每日 Token 用量账本不可用，已停止模型调用") from exc
    if row and row[1]:
        raise DailyTokenLimitExceeded("模型服务未返回可计量用量，今日模型调用已停止")
    used = int(row[0]) if row else 0
    if used >= limit:
        raise DailyTokenLimitExceeded(f"已达到每日 Token 上限（{used}/{limit}）")


def record_daily_token_usage(owner_id: str, usage: Any) -> bool:
    """Persist provider-reported usage; block the owner for the day if absent."""
    if int(get_config().security.daily_token_limit) <= 0:
        return True
    if not isinstance(usage, dict):
        usage = {}
    try:
        total = int(usage.get("total_tokens") or 0)
        if total <= 0:
            total = int(usage.get("prompt_tokens") or 0) + int(
                usage.get("completion_tokens") or 0)
    except (TypeError, ValueError, OverflowError):
        total = 0
    day = datetime.now(timezone.utc).date().isoformat()
    blocked = int(total <= 0)
    try:
        with closing(_usage_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """INSERT INTO daily_token_usage
                   (usage_date, owner_id, total_tokens, blocked) VALUES (?, ?, ?, ?)
                   ON CONFLICT(usage_date, owner_id) DO UPDATE SET
                     total_tokens=total_tokens + excluded.total_tokens,
                     blocked=MAX(blocked, excluded.blocked)""",
                (day, owner_id, max(0, total), blocked),
            )
            conn.commit()
    except Exception as exc:  # fail closed if accounting is unavailable
        logger.error("[limits] cannot record daily token usage: %s", exc)
        raise DailyTokenLimitExceeded("无法记录模型 Token 用量，已停止后续模型调用") from exc
    return not blocked


class DailyTokenLimitExceeded(RuntimeError):
    """Daily provider-usage quota reached or could not be metered safely."""
