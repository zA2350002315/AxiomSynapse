"""进程内请求限流和每日模型用量上限。"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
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
            reserved_tokens INTEGER NOT NULL DEFAULT 0,
            blocked INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (usage_date, owner_id)
        )"""
    )
    columns = {row[1] for row in conn.execute("PRAGMA table_info(daily_token_usage)")}
    if "reserved_tokens" not in columns:
        try:
            conn.execute(
                "ALTER TABLE daily_token_usage ADD COLUMN reserved_tokens INTEGER NOT NULL DEFAULT 0"
            )
        except sqlite3.OperationalError:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(daily_token_usage)")}
            if "reserved_tokens" not in columns:
                raise
    conn.execute(
        """CREATE TABLE IF NOT EXISTS daily_token_reservations (
            reservation_id TEXT PRIMARY KEY,
            usage_date TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            reserved_tokens INTEGER NOT NULL
        )"""
    )
    conn.commit()
    return conn


def estimate_token_reservation(messages: Any, options: Any = None,
                               max_output_tokens: Any = None) -> Optional[int]:
    """Conservatively estimate input bytes plus a known provider output cap."""
    if isinstance(max_output_tokens, bool):
        return None
    try:
        output_limit = int(max_output_tokens)
    except (TypeError, ValueError, OverflowError):
        return None
    if output_limit <= 0:
        return None
    try:
        payload = json.dumps(
            {"messages": messages, "options": options or {}},
            ensure_ascii=False, separators=(",", ":"), default=str,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        return None
    message_count = len(messages) if isinstance(messages, list) else 1
    # 混合 JSON Schema（ASCII 为主）与中文正文按 ~3 字符/token 估算，避免 87 个工具 schema 预扣膨胀 3~4 倍
    est_input = (len(payload) + 2) // 3
    est_output = min(output_limit, 16384)
    return est_input + message_count * 8 + est_output + 32


def reserve_daily_token_usage(owner_id: str, requested_tokens: Optional[int]) -> Optional[str]:
    """Atomically reserve capacity; an unknown request size reserves the remaining day."""
    limit = int(get_config().security.daily_token_limit)
    if limit <= 0:
        return None
    requested = None
    if requested_tokens is not None:
        try:
            requested = max(1, int(requested_tokens))
        except (TypeError, ValueError, OverflowError):
            requested = None
    day = datetime.now(timezone.utc).date().isoformat()
    reservation_id = uuid.uuid4().hex
    try:
        with closing(_usage_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM daily_token_reservations WHERE usage_date < ?", (day,)
            )
            conn.execute(
                "INSERT OR IGNORE INTO daily_token_usage (usage_date, owner_id) VALUES (?, ?)",
                (day, owner_id),
            )
            row = conn.execute(
                "SELECT total_tokens, reserved_tokens, blocked FROM daily_token_usage "
                "WHERE usage_date=? AND owner_id=?", (day, owner_id)
            ).fetchone()
            used, reserved, blocked = map(int, row)
            if blocked:
                raise DailyTokenLimitExceeded("模型服务未返回可计量用量，今日模型调用已停止")
            available = limit - used - reserved
            requested = available if requested is None else requested
            if requested <= 0 or requested > available:
                raise DailyTokenLimitExceeded(f"每日 Token 额度不足（剩余 {max(0, available)}）")
            conn.execute(
                "UPDATE daily_token_usage SET reserved_tokens=reserved_tokens+? "
                "WHERE usage_date=? AND owner_id=?", (requested, day, owner_id)
            )
            conn.execute(
                "INSERT INTO daily_token_reservations VALUES (?, ?, ?, ?)",
                (reservation_id, day, owner_id, requested),
            )
            conn.commit()
    except DailyTokenLimitExceeded:
        raise
    except Exception as exc:  # fail closed if accounting is unavailable
        logger.error("[limits] cannot reserve daily token usage: %s", exc)
        raise DailyTokenLimitExceeded("每日 Token 额度账本不可用，已停止模型调用") from exc
    return reservation_id


def release_daily_token_reservation(reservation_id: Optional[str]) -> None:
    """Release a reservation when the provider call fails before returning usage."""
    if not reservation_id:
        return
    try:
        with closing(_usage_db()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT usage_date, owner_id, reserved_tokens FROM daily_token_reservations "
                "WHERE reservation_id=?", (reservation_id,)
            ).fetchone()
            if row:
                day, owner_id, reserved = row
                conn.execute(
                    "UPDATE daily_token_usage SET reserved_tokens=MAX(0, reserved_tokens-?) "
                    "WHERE usage_date=? AND owner_id=?", (reserved, day, owner_id)
                )
                conn.execute(
                    "DELETE FROM daily_token_reservations WHERE reservation_id=?",
                    (reservation_id,),
                )
            conn.commit()
    except Exception as exc:
        logger.error("[limits] cannot release daily token reservation: %s", exc)
        raise DailyTokenLimitExceeded("无法释放每日 Token 预留额度") from exc


def check_daily_token_limit(owner_id: str) -> None:
    """Reject the next model call when actual plus reserved usage reaches the limit."""
    limit = int(get_config().security.daily_token_limit)
    if limit <= 0:
        return
    day = datetime.now(timezone.utc).date().isoformat()
    try:
        with closing(_usage_db()) as conn:
            row = conn.execute(
                "SELECT total_tokens, reserved_tokens, blocked FROM daily_token_usage "
                "WHERE usage_date=? AND owner_id=?", (day, owner_id)
            ).fetchone()
    except Exception as exc:  # fail closed if accounting is unavailable
        logger.error("[limits] cannot read daily token usage: %s", exc)
        raise DailyTokenLimitExceeded("每日 Token 用量账本不可用，已停止模型调用") from exc
    if row and row[2]:
        raise DailyTokenLimitExceeded("模型服务未返回可计量用量，今日模型调用已停止")
    used = int(row[0]) if row else 0
    reserved = int(row[1]) if row else 0
    if used + reserved >= limit:
        raise DailyTokenLimitExceeded(f"已达到每日 Token 上限（{used + reserved}/{limit}）")


def record_daily_token_usage(owner_id: str, usage: Any,
                             reservation_id: Optional[str] = None) -> bool:
    """Persist provider-reported usage; block the owner for the day if absent."""
    limit = int(get_config().security.daily_token_limit)
    if limit <= 0 and not reservation_id:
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
            if reservation_id:
                reservation = conn.execute(
                    "SELECT usage_date, owner_id, reserved_tokens "
                    "FROM daily_token_reservations WHERE reservation_id=?",
                    (reservation_id,),
                ).fetchone()
                if not reservation or reservation[1] != owner_id:
                    raise DailyTokenLimitExceeded("模型 Token 用量预留记录丢失")
                reserved_day, _, reserved = reservation
                row = conn.execute(
                    "SELECT total_tokens, reserved_tokens FROM daily_token_usage "
                    "WHERE usage_date=? AND owner_id=?", (reserved_day, owner_id)
                ).fetchone()
                if not row:
                    raise DailyTokenLimitExceeded("模型 Token 用量账本记录丢失")
                new_total = int(row[0]) + max(0, total)
                remaining_reserved = max(0, int(row[1]) - int(reserved))
                blocked = int(limit > 0 and (blocked or
                               new_total + remaining_reserved > limit))
                conn.execute(
                    "UPDATE daily_token_usage SET total_tokens=?, reserved_tokens=?, "
                    "blocked=MAX(blocked, ?) WHERE usage_date=? AND owner_id=?",
                    (new_total, remaining_reserved, blocked, reserved_day, owner_id),
                )
                conn.execute(
                    "DELETE FROM daily_token_reservations WHERE reservation_id=?",
                    (reservation_id,),
                )
                conn.commit()
                return not blocked
            conn.execute(
                """INSERT INTO daily_token_usage
                   (usage_date, owner_id, total_tokens, blocked) VALUES (?, ?, ?, ?)
                   ON CONFLICT(usage_date, owner_id) DO UPDATE SET
                     total_tokens=total_tokens + excluded.total_tokens,
                     blocked=MAX(blocked, excluded.blocked)""",
                (day, owner_id, max(0, total), blocked),
            )
            conn.commit()
    except DailyTokenLimitExceeded:
        raise
    except Exception as exc:  # fail closed if accounting is unavailable
        logger.error("[limits] cannot record daily token usage: %s", exc)
        raise DailyTokenLimitExceeded("无法记录模型 Token 用量，已停止后续模型调用") from exc
    return not blocked


class DailyTokenLimitExceeded(RuntimeError):
    """Daily provider-usage quota reached or could not be metered safely."""
