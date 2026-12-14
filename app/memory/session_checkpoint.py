"""app/session_checkpoint.py — 会话检查点状态机与异常恢复（任务5）。

在现有 ``SQLiteCheckpointSaver``（已持久化完整 SynapseState：消息/scratchpad/plan）
之上增加一层**状态元数据**追踪，实现崩溃/重启后的会话恢复：

- **状态机**：``running`` → ``completed`` / ``interrupted`` / ``discarded``
- **启动恢复检测**：进程启动时扫描上次标记为 ``running`` 的会话，标记为 ``interrupted``
- **幂等性**：记录最后完成的工具调用 ID，恢复时跳过已完成的调用
- **副作用标记**：有未完成副作用（文件写入等）的会话，恢复时提示用户确认
- **优雅退出**：``atexit`` + signal 处理器在退出前把所有 ``running`` 会话落盘

数据库：``session_checkpoints.db``（独立于 checkpoint.db，避免 schema 冲突）。
配置：``SA_RECOVERY_CHECKPOINT_INTERVAL``（默认 5 秒，本实现优先每条消息后保存）、
      ``SA_AUTO_RECOVERY``（默认 true，启动后自动恢复最近 interrupted 会话）。
"""
from __future__ import annotations

import atexit
import json
import logging
import os
import signal
import sqlite3
import threading
import time
from dataclasses import dataclass, field, asdict
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

logger = logging.getLogger("synapse_agent.session_checkpoint")


# ============================================================================
# 状态枚举
# ============================================================================

class SessionStatus:
    """会话检查点状态机。

    流转：
      running   → completed    （正常完成）
      running   → interrupted  （进程崩溃/重启，由启动检测标记）
      interrupted → recovered  （用户手动或自动恢复）
      interrupted → discarded  （用户放弃）
      recovered → completed    （恢复后正常完成）
    """
    RUNNING = "running"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    DISCARDED = "discarded"
    RECOVERED = "recovered"

    # 需要恢复的活跃状态
    ACTIVE = (RUNNING, INTERRUPTED, RECOVERED)
    # 终态（不需要恢复）
    TERMINAL = (COMPLETED, DISCARDED)


# ============================================================================
# 数据模型
# ============================================================================

@dataclass
class SessionCheckpoint:
    """单个会话的检查点元数据。"""
    thread_id: str
    status: str = SessionStatus.RUNNING
    last_tool_call_id: Optional[str] = None
    has_pending_effects: bool = False
    summary: str = ""
    message_count: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        return d

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "SessionCheckpoint":
        return cls(
            thread_id=row["thread_id"],
            status=row["status"],
            last_tool_call_id=row["last_tool_call_id"],
            has_pending_effects=bool(row["has_pending_effects"]),
            summary=row["summary"] or "",
            message_count=row["message_count"] or 0,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            metadata=json.loads(row["metadata"]) if row["metadata"] else {},
        )


# ============================================================================
# 存储层
# ============================================================================

class SessionCheckpointStore:
    """会话检查点元数据存储（SQLite，短连接 + WAL）。

    与 ``SQLiteCheckpointSaver`` 互补：本层只存状态元数据（轻量），
    完整会话状态（消息/scratchpad/plan）由 saver 持久化。
    """

    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            from app.infra.storage import db_path as _resolve
            db_path = str(_resolve("session_checkpoints"))
        self._db_path = db_path
        os.makedirs(os.path.dirname(self._db_path) or ".", exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _get_conn(self):
        conn = sqlite3.connect(self._db_path, timeout=10)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self):
        with self._get_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS session_checkpoints (
                    thread_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'running',
                    last_tool_call_id TEXT,
                    has_pending_effects INTEGER NOT NULL DEFAULT 0,
                    summary TEXT DEFAULT '',
                    message_count INTEGER DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    metadata TEXT
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sc_status ON session_checkpoints(status)")
            conn.commit()

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def upsert(self, cp: SessionCheckpoint) -> None:
        """插入或更新检查点（幂等：相同 thread_id 覆盖）。"""
        cp.updated_at = time.time()
        with self._lock, self._get_conn() as conn:
            from app.infra.http_utils import execution_owner
            existing = conn.execute("SELECT metadata FROM session_checkpoints WHERE thread_id=?", (cp.thread_id,)).fetchone()
            owner = (json.loads(existing["metadata"] or "{}").get("owner_id", "local")
                     if existing else execution_owner.get())
            cp.metadata = {**cp.metadata, "owner_id": owner}
            conn.execute("""
                INSERT INTO session_checkpoints
                    (thread_id, status, last_tool_call_id, has_pending_effects,
                     summary, message_count, created_at, updated_at, metadata)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(thread_id) DO UPDATE SET
                    status = excluded.status,
                    last_tool_call_id = excluded.last_tool_call_id,
                    has_pending_effects = CASE WHEN excluded.status = 'running'
                        THEN MAX(session_checkpoints.has_pending_effects, excluded.has_pending_effects)
                        ELSE excluded.has_pending_effects END,
                    summary = excluded.summary, message_count = excluded.message_count,
                    created_at = excluded.created_at, updated_at = excluded.updated_at,
                    metadata = excluded.metadata
            """, (
                cp.thread_id, cp.status, cp.last_tool_call_id,
                1 if cp.has_pending_effects else 0,
                cp.summary, cp.message_count,
                cp.created_at, cp.updated_at,
                json.dumps(cp.metadata, ensure_ascii=False),
            ))
            conn.commit()

    def mark_pending_effects(self, thread_id: str) -> None:
        with self._lock, self._get_conn() as conn:
            from app.infra.http_utils import execution_owner
            now = time.time()
            conn.execute(
                "INSERT INTO session_checkpoints (thread_id, status, has_pending_effects, created_at, updated_at, metadata) "
                "VALUES (?, 'running', 1, ?, ?, ?) ON CONFLICT(thread_id) DO UPDATE SET "
                "status = 'running', has_pending_effects = 1, updated_at = excluded.updated_at",
                (thread_id, now, now, json.dumps({"owner_id": execution_owner.get()})),
            )

    def get(self, thread_id: str) -> Optional[SessionCheckpoint]:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM session_checkpoints WHERE thread_id = ?",
                (thread_id,)).fetchone()
            return SessionCheckpoint.from_row(row) if row else None

    def list_by_status(self, statuses: List[str]) -> List[SessionCheckpoint]:
        """按状态列表查询（按 updated_at DESC）。"""
        placeholders = ",".join("?" for _ in statuses)
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM session_checkpoints WHERE status IN ({placeholders}) "
                f"ORDER BY updated_at DESC",
                statuses).fetchall()
        return [SessionCheckpoint.from_row(r) for r in rows]

    def mark_recovered(self, checkpoint: SessionCheckpoint) -> bool:
        """Only transition the exact checkpoint the caller inspected."""
        with self._lock, self._get_conn() as conn:
            cur = conn.execute(
                "UPDATE session_checkpoints SET status=?, updated_at=? "
                "WHERE thread_id=? AND status=? AND updated_at=?",
                (SessionStatus.RECOVERED, time.time(), checkpoint.thread_id,
                 checkpoint.status, checkpoint.updated_at))
            return cur.rowcount == 1

    def delete(self, thread_id: str, *, expected: Optional[SessionCheckpoint] = None) -> bool:
        with self._lock, self._get_conn() as conn:
            condition = " AND status=? AND updated_at=?" if expected is not None else ""
            params = (thread_id, expected.status, expected.updated_at) if expected is not None else (thread_id,)
            cur = conn.execute(
                "DELETE FROM session_checkpoints WHERE thread_id = ?" + condition, params)
            conn.commit()
            return cur.rowcount > 0

    def mark_interrupted_all_running(self) -> int:
        """把所有 ``running`` 状态标记为 ``interrupted``（启动时调用）。

        Returns:
            被标记的会话数。
        """
        with self._lock, self._get_conn() as conn:
            cur = conn.execute(
                "UPDATE session_checkpoints SET status = 'interrupted', "
                "updated_at = ? WHERE status = 'running'",
                (time.time(),))
            conn.commit()
            return cur.rowcount


# ============================================================================
# 全局单例与便捷函数
# ============================================================================

_store: Optional[SessionCheckpointStore] = None
_store_lock = threading.Lock()


def get_store() -> SessionCheckpointStore:
    """获取全局 SessionCheckpointStore 单例。"""
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = SessionCheckpointStore()
    return _store


def reset_store() -> None:
    """重置单例（测试用）。"""
    global _store
    with _store_lock:
        _store = None


# ----------------------------------------------------------------------------
# 便捷 API（供 agent_engine / bootstrap / API 层调用）
# ----------------------------------------------------------------------------

def save_checkpoint(thread_id: str, state: Any, *,
                     status: str = SessionStatus.RUNNING,
                     last_tool_call_id: Optional[str] = None,
                     has_pending_effects: bool = False,
                     summary: str = "") -> None:
    """保存会话检查点元数据。

    Args:
        thread_id: 会话 ID
        state: SynapseState 实例（用于提取 message_count / summary）
        status: 会话状态
        last_tool_call_id: 最后完成的工具调用 ID（幂等性）
        has_pending_effects: 是否有未完成的副作用操作
        summary: 简短摘要（供 UI 显示）
    """
    store = get_store()
    existing = store.get(thread_id)
    if existing is not None and status == SessionStatus.RUNNING:
        # 增量更新：保留 created_at
        cp = existing
        cp.status = status
        if last_tool_call_id:
            cp.last_tool_call_id = last_tool_call_id
        cp.has_pending_effects = has_pending_effects
        if summary:
            cp.summary = summary
        cp.message_count = len(getattr(state, "messages", []) or [])
    else:
        cp = SessionCheckpoint(
            thread_id=thread_id,
            status=status,
            last_tool_call_id=last_tool_call_id,
            has_pending_effects=has_pending_effects,
            summary=summary,
            message_count=len(getattr(state, "messages", []) or []),
        )
    try:
        store.upsert(cp)
    except Exception as exc:  # noqa: BLE001 - 检查点保存失败不影响主流程
        logger.warning("[checkpoint] 保存检查点失败 thread=%s: %s", thread_id[-8:], exc)


def load_checkpoint(thread_id: str) -> Optional[SessionCheckpoint]:
    """加载会话检查点元数据。"""
    return get_store().get(thread_id)


def list_interrupted_sessions() -> List[Dict[str, Any]]:
    """列出所有 interrupted 状态的会话（供 API / UI 调用）。"""
    cps = get_store().list_by_status([SessionStatus.INTERRUPTED])
    return [cp.to_dict() for cp in cps]


def delete_checkpoint(thread_id: str) -> bool:
    """删除会话检查点（放弃恢复）。"""
    try:
        return get_store().delete(thread_id)
    except Exception:  # noqa: BLE001
        return False


def mark_running(thread_id: str, state: Any, *,
                 last_tool_call_id: Optional[str] = None,
                 summary: str = "") -> None:
    """标记会话为 running（新消息开始时调用）。"""
    save_checkpoint(thread_id, state, status=SessionStatus.RUNNING,
                    last_tool_call_id=last_tool_call_id, summary=summary)


def mark_completed(thread_id: str, state: Any, *,
                   last_tool_call_id: Optional[str] = None) -> None:
    """标记会话为 completed（消息正常完成时调用）。"""
    save_checkpoint(thread_id, state, status=SessionStatus.COMPLETED,
                    last_tool_call_id=last_tool_call_id)


def mark_interrupted(thread_id: str, state: Any) -> None:
    """Retain the original recovery evidence when execution stops without acceptance."""
    store = get_store()
    checkpoint = store.get(thread_id) or SessionCheckpoint(thread_id=thread_id)
    checkpoint.status = SessionStatus.INTERRUPTED
    checkpoint.message_count = len(getattr(state, "messages", []) or [])
    store.upsert(checkpoint)


def mark_interrupted_on_startup() -> int:
    """启动时把所有 running 标记为 interrupted。

    Returns:
        被标记的会话数。
    """
    try:
        n = get_store().mark_interrupted_all_running()
        if n > 0:
            logger.info("[recovery] 检测到 %d 个未完成会话，已标记为 interrupted", n)
        return n
    except Exception as exc:  # noqa: BLE001
        logger.warning("[recovery] 启动检测失败: %s", exc)
        return 0


# ============================================================================
# 优雅退出：atexit + signal 处理
# ============================================================================

_shutdown_registered = False
_active_threads: Dict[str, Any] = {}  # thread_id → state（弱引用风格，由 agent_engine 维护）


def register_active_session(thread_id: str, state: Any) -> None:
    """注册进行中的会话（供退出时落盘）。"""
    _active_threads[thread_id] = state


def unregister_active_session(thread_id: str) -> None:
    """注销进行中的会话。"""
    _active_threads.pop(thread_id, None)


def is_session_active(thread_id: str) -> bool:
    return thread_id in _active_threads


def _save_all_active_on_shutdown() -> None:
    """退出时把所有进行中的会话检查点落盘。"""
    if not _active_threads:
        return
    logger.info("[recovery] 退出时保存 %d 个进行中会话检查点", len(_active_threads))
    for thread_id, state in list(_active_threads.items()):
        try:
            save_checkpoint(thread_id, state, status=SessionStatus.RUNNING)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[recovery] 退出保存失败 thread=%s: %s", thread_id[-8:], exc)


def setup_shutdown_hooks() -> None:
    """注册 atexit + signal 处理器（幂等）。"""
    global _shutdown_registered
    if _shutdown_registered:
        return
    _shutdown_registered = True

    # atexit：正常 Python 退出时触发
    atexit.register(_save_all_active_on_shutdown)

    # signal：SIGINT（Ctrl+C）/ SIGTERM（kill）/ SIGBREAK（Windows）
    def _handler(signum, frame):
        _save_all_active_on_shutdown()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handler)
            except (ValueError, OSError, RuntimeError):
                # Windows 非主线程不支持 / 已被其他处理器占用
                pass
    logger.info("[recovery] 优雅退出钩子已注册（atexit + signal）")
