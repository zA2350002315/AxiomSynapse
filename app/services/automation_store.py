"""automation_store —— 定时任务存储与排程解析（对齐 WorkBuddy automation 能力）。

数据源：automations.db（SQLite，项目根；SA_AUTOMATION_DB 可覆盖）。
排程语法（v1 两种，够覆盖日报/周报/周期巡检）：
- ``every:<N><m|h>``   间隔执行，如 every:30m / every:2h
- ``daily:HH:MM``      每天固定时刻，如 daily:09:30
本地时区。next_run 由引擎推进（执行完成才排下一次），执行中不重复触发。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

# 统一经 app.storage 解析：SA_AUTOMATION_DB 覆盖 > config.storage.automation_db > data/automation.db
from app.storage import db_path as _db_path, connect as _storage_connect, ensure_schema

_DB_PATH = str(_db_path("automation"))
_LOCK = threading.Lock()

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{1,40}$")
_EVERY_RE = re.compile(r"^every:(\d+)(m|h)$")
_DAILY_RE = re.compile(r"^daily:([01]?\d|2[0-3]):([0-5]\d)$")


def _conn() -> sqlite3.Connection:
    return _storage_connect(_DB_PATH, row_factory=sqlite3.Row)


@contextmanager
def _write():
    with _LOCK:
        conn = _conn()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


_AUTOMATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS automations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    prompt TEXT NOT NULL,
    schedule TEXT NOT NULL,
    enabled INTEGER DEFAULT 1,
    created_at REAL,
    last_run REAL,
    next_run REAL,
    last_status TEXT,
    last_result TEXT
);
"""


def _ensure_schema(conn: sqlite3.Connection) -> None:
    ensure_schema(conn, "automation", [_AUTOMATIONS_SCHEMA])


def parse_schedule(spec: str) -> str:
    """校验排程语法，合法原样返回，非法抛 ValueError。"""
    s = (spec or "").strip().lower()
    if _EVERY_RE.match(s) or _DAILY_RE.match(s):
        return s
    raise ValueError("schedule 需为 every:<N>m|<N>h（如 every:30m）或 daily:HH:MM（如 daily:09:30）")


def next_run_after(spec: str, now: Optional[float] = None) -> float:
    """计算 spec 在 now 之后的下一次触发时刻（本地时区）。"""
    now = now if now is not None else time.time()
    s = parse_schedule(spec)
    m = _EVERY_RE.match(s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return now + n * (3600.0 if unit == "h" else 60.0)
    m = _DAILY_RE.match(s)
    assert m
    hh, mm = int(m.group(1)), int(m.group(2))
    lt = time.localtime(now)
    candidate = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
    return candidate if candidate > now else candidate + 86400.0


def create(name: str, prompt: str, schedule: str) -> Dict[str, Any]:
    """新增定时任务（name 唯一；next_run 立即计算）。"""
    name = (name or "").strip()
    if not _NAME_RE.match(name):
        raise ValueError("name 需为 2-40 位字母数字/_/-")
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("prompt 不能为空")
    schedule = parse_schedule(schedule)
    now = time.time()
    with _write() as c:
        _ensure_schema(c)
        try:
            c.execute(
                "INSERT INTO automations (name, prompt, schedule, enabled, created_at, next_run)"
                " VALUES (?, ?, ?, 1, ?, ?)",
                (name, prompt, schedule, now, next_run_after(schedule, now)),
            )
        except sqlite3.IntegrityError:
            raise ValueError(f"任务名 '{name}' 已存在") from None
    return get_by_name(name) or {}


def list_all() -> List[Dict[str, Any]]:
    with _LOCK:
        conn = _conn()
        try:
            _ensure_schema(conn)
            rows = conn.execute("SELECT * FROM automations ORDER BY id").fetchall()
        finally:
            conn.close()
    return [dict(r) for r in rows]


def get_by_name(name: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        conn = _conn()
        try:
            _ensure_schema(conn)
            r = conn.execute("SELECT * FROM automations WHERE name=?", (name,)).fetchone()
        finally:
            conn.close()
    return dict(r) if r else None


def delete(name: str) -> bool:
    with _write() as c:
        _ensure_schema(c)
        cur = c.execute("DELETE FROM automations WHERE name=?", (name,))
        return cur.rowcount > 0


def set_enabled(name: str, enabled: bool) -> Optional[Dict[str, Any]]:
    with _write() as c:
        _ensure_schema(c)
        c.execute("UPDATE automations SET enabled=? WHERE name=?", (1 if enabled else 0, name))
    return get_by_name(name)


def due(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """到期待执行的启用任务（next_run <= now）。"""
    now = now if now is not None else time.time()
    with _LOCK:
        conn = _conn()
        try:
            _ensure_schema(conn)
            rows = conn.execute(
                "SELECT * FROM automations WHERE enabled=1 AND next_run IS NOT NULL AND next_run <= ?",
                (now,),
            ).fetchall()
        finally:
            conn.close()
    return [dict(r) for r in rows]


def mark_running(aid: int, schedule: str) -> None:
    """标记开始执行，并**立即推进 next_run**——执行中不重复触发，长任务挂起时
    也不会因 next_run 停在过去而被重启后的调度器无限重拾。"""
    with _write() as c:
        _ensure_schema(c)
        c.execute(
            "UPDATE automations SET last_status='running', next_run=? WHERE id=?",
            (next_run_after(schedule), aid))


def sweep_stale_running() -> int:
    """启动时清扫僵尸 running 行（进程被杀/崩溃导致执行无果）→ 标记中断错误并重排。

    返回清扫条数。缺这步时，这些行会以「过期 next_run + running」被重启后立刻重拾。
    """
    with _write() as c:
        _ensure_schema(c)
        rows = c.execute(
            "SELECT id, schedule FROM automations WHERE last_status='running'").fetchall()
        for r in rows:
            c.execute(
                "UPDATE automations SET last_status='error', last_result=?, next_run=? WHERE id=?",
                ("执行中断（引擎重启时任务未完成）", next_run_after(r["schedule"]), r["id"]))
    return len(rows)


def finish(aid: int, status: str, result: str, schedule: str) -> None:
    """记录执行结果并推进 next_run（执行完成才排下一次，执行中不重复触发）。"""
    with _write() as c:
        _ensure_schema(c)
        c.execute(
            "UPDATE automations SET last_status=?, last_result=?, last_run=?, next_run=? WHERE id=?",
            (status, (result or "")[:2000], time.time(), next_run_after(schedule), aid),
        )


def to_json(rows: List[Dict[str, Any]]) -> str:
    return json.dumps(rows, ensure_ascii=False, indent=1, default=str)
