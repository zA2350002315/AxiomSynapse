"""Durable Execution 任务管理器。

负责任务的创建、查询、状态流转、检查点管理、事件记录。
使用 SQLite 持久化，支持任务列表、分页、搜索。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Tuple

from .models import Task, TaskStatus, Checkpoint, ExecutionEvent


class TaskManager:
    """任务管理器。

    提供任务的完整生命周期管理：
    - 创建任务
    - 查询任务（单个 / 列表 / 分页 / 搜索）
    - 状态流转（start/pause/resume/cancel/fail/complete）
    - 检查点管理（save/load/list）
    - 事件记录（record_event/list_events）
    """

    def __init__(self, db_path: Optional[str] = None):
        from app.storage import db_path as _resolve
        self.db_path = db_path or str(_resolve("durable_tasks"))
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()

    @contextmanager
    def _get_conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self):
        """初始化数据库表。"""
        with self._get_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    thread_id TEXT,
                    name TEXT,
                    description TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    input TEXT,
                    output TEXT,
                    error TEXT,
                    current_step INTEGER DEFAULT 0,
                    total_steps INTEGER DEFAULT 0,
                    progress REAL DEFAULT 0.0,
                    created_at REAL NOT NULL,
                    started_at REAL,
                    completed_at REAL,
                    updated_at REAL NOT NULL,
                    last_checkpoint_id TEXT,
                    pause_reason TEXT,
                    metadata TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    thread_id TEXT,
                    step INTEGER DEFAULT 0,
                    node_name TEXT,
                    state TEXT,
                    pending_writes TEXT,
                    created_at REAL NOT NULL,
                    metadata TEXT,
                    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS execution_events (
                    event_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    node_name TEXT,
                    step INTEGER DEFAULT 0,
                    timestamp REAL NOT NULL,
                    data TEXT,
                    duration_ms REAL,
                    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_thread ON tasks(thread_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_checkpoints_task ON checkpoints(task_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_checkpoints_branch ON checkpoints(task_id, thread_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_task ON execution_events(task_id)")
            conn.commit()

    # ========================================================================
    # 任务 CRUD
    # ========================================================================

    def create_task(
        self,
        name: str,
        input: Dict[str, Any],
        thread_id: str = "",
        description: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Task:
        """创建新任务。"""
        task = Task(
            name=name,
            description=description,
            thread_id=thread_id,
            input=input,
            metadata=metadata or {},
        )
        with self._get_conn() as conn:
            conn.execute(
                """INSERT INTO tasks (task_id, thread_id, name, description, status, input,
                   created_at, updated_at, metadata) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    task.task_id, task.thread_id, task.name, task.description,
                    task.status.value, json.dumps(task.input, ensure_ascii=False),
                    task.created_at, task.updated_at, json.dumps(task.metadata, ensure_ascii=False),
                ),
            )
            conn.commit()
        return task

    def get_task(self, task_id: str) -> Optional[Task]:
        """获取单个任务。"""
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            if row is None:
                return None
            return self._row_to_task(row)

    def list_tasks(
        self,
        status: Optional[TaskStatus] = None,
        thread_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        q: str = "",
        owner_id: Optional[str] = None,
    ) -> Tuple[List[Task], int]:
        """列出任务（支持分页、状态过滤、搜索）。

        Returns:
            (tasks, total)
        """
        conditions = []
        params = []
        if status:
            conditions.append("status = ?")
            params.append(status.value)
        if thread_id:
            conditions.append("thread_id = ?")
            params.append(thread_id)
        if q:
            conditions.append("(name LIKE ? OR description LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%"])

        if owner_id is not None:
            conditions.append("json_extract(metadata, '$.owner_id') = ?")
            params.append(owner_id)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""

        with self._get_conn() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM tasks{where}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM tasks{where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                params + [page_size, (page - 1) * page_size],
            ).fetchall()

        tasks = [self._row_to_task(row) for row in rows]
        return tasks, total

    def list_recoverable_tasks(self) -> List[Task]:
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status IN ('pending', 'running') ORDER BY created_at"
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def _row_to_task(self, row: sqlite3.Row) -> Task:
        """将数据库行转换为 Task 对象。"""
        return Task(
            task_id=row["task_id"],
            thread_id=row["thread_id"] or "",
            name=row["name"] or "",
            description=row["description"] or "",
            status=TaskStatus(row["status"]),
            input=json.loads(row["input"]) if row["input"] else {},
            output=json.loads(row["output"]) if row["output"] else None,
            error=row["error"],
            current_step=row["current_step"] or 0,
            total_steps=row["total_steps"] or 0,
            progress=row["progress"] or 0.0,
            created_at=row["created_at"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            updated_at=row["updated_at"],
            last_checkpoint_id=row["last_checkpoint_id"],
            pause_reason=row["pause_reason"],
            metadata=json.loads(row["metadata"]) if row["metadata"] else {},
        )

    def _update_task(self, task_id: str, **fields):
        """更新任务字段。"""
        if not fields:
            return
        for key in ("metadata", "input", "output"):
            if key in fields and isinstance(fields[key], (dict, list)):
                fields[key] = json.dumps(fields[key], ensure_ascii=False)
        fields["updated_at"] = time.time()
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [task_id]
        with self._get_conn() as conn:
            conn.execute(f"UPDATE tasks SET {set_clause} WHERE task_id = ?", values)
            conn.commit()

    def update_details(self, task_id: str, fields: dict):
        """Patch editable metadata without overwriting concurrent step progress."""
        fields = dict(fields)
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT metadata FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            if "metadata" in fields:
                metadata = json.loads(row["metadata"] or "{}")
                metadata.update(fields["metadata"])
                fields["metadata"] = json.dumps(metadata, ensure_ascii=False)
            fields["updated_at"] = time.time()
            columns = ",".join(f"{key}=?" for key in fields)
            conn.execute(f"UPDATE tasks SET {columns} WHERE task_id=?", [*fields.values(), task_id])

    # ========================================================================
    # 状态流转
    # ========================================================================

    def start_task(self, task_id: str) -> Optional[Task]:
        """标记任务开始执行。"""
        return self._transition(task_id, (TaskStatus.PENDING, TaskStatus.PAUSED),
                                start_clock=True, status=TaskStatus.RUNNING.value,
                                pause_reason=None, error=None)

    def _transition(self, task_id, allowed, *, start_clock=False, **fields):
        """Check and change status in one write, so cancellation cannot be overwritten."""
        now = time.time()
        fields["updated_at"] = now
        columns = [f"{key}=?" for key in fields]
        values = list(fields.values())
        if start_clock:
            columns.append("started_at=COALESCE(started_at, ?)")
            values.append(now)
        statuses = [status.value for status in allowed]
        with self._get_conn() as conn:
            changed = conn.execute(
                f"UPDATE tasks SET {','.join(columns)} WHERE task_id=? AND status IN ({','.join('?' for _ in statuses)})",
                [*values, task_id, *statuses])
            if not changed.rowcount:
                return None
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            return self._row_to_task(row)

    def pause_task(self, task_id: str, reason: str = "") -> Optional[Task]:
        """暂停任务。"""
        return self._transition(
            task_id, (TaskStatus.RUNNING,),
            status=TaskStatus.PAUSED.value,
            pause_reason=reason,
        )

    def complete_task(self, task_id: str, output: Dict[str, Any]) -> Optional[Task]:
        """标记任务完成。"""
        return self._transition(
            task_id, (TaskStatus.RUNNING,),
            status=TaskStatus.COMPLETED.value,
            output=json.dumps(output, ensure_ascii=False),
            error=None,
            completed_at=time.time(),
            progress=1.0,
        )

    def fail_task(self, task_id: str, error: str) -> Optional[Task]:
        """标记任务失败。"""
        return self._transition(
            task_id, (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.FAILED),
            status=TaskStatus.FAILED.value,
            error=error,
            completed_at=time.time(),
        )

    def cancel_task(self, task_id: str) -> Optional[Task]:
        """取消任务。"""
        return self._transition(
            task_id, (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.PAUSED),
            status=TaskStatus.CANCELLED.value,
            completed_at=time.time(),
        )

    def update_progress(self, task_id: str, step: int, progress: float, total_steps: int = 0):
        """更新任务进度。"""
        fields = {"current_step": step, "progress": min(1.0, max(0.0, progress))}
        if total_steps > 0:
            fields["total_steps"] = total_steps
        self._update_task(task_id, **fields)

    # ========================================================================
    # 检查点管理
    # ========================================================================

    def save_checkpoint(
        self,
        task_id: str,
        thread_id: str,
        step: int,
        node_name: str,
        state: Dict[str, Any],
        pending_writes: Optional[List[Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Checkpoint:
        """保存检查点。"""
        ckpt = Checkpoint(
            task_id=task_id,
            thread_id=thread_id,
            step=step,
            node_name=node_name,
            state=state,
            pending_writes=pending_writes or [],
            metadata=metadata or {},
        )
        with self._get_conn() as conn:
            conn.execute(
                """INSERT INTO checkpoints (checkpoint_id, task_id, thread_id, step, node_name,
                   state, pending_writes, created_at, metadata) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    ckpt.checkpoint_id, ckpt.task_id, ckpt.thread_id, ckpt.step, ckpt.node_name,
                    json.dumps(ckpt.state, ensure_ascii=False),
                    json.dumps(ckpt.pending_writes, ensure_ascii=False),
                    ckpt.created_at, json.dumps(ckpt.metadata, ensure_ascii=False),
                ),
            )
            if ckpt.metadata.get("workspace_step"):
                if isinstance(ckpt.metadata.get("resources"),dict):
                    row = conn.execute("SELECT metadata FROM tasks WHERE task_id=?",(task_id,)).fetchone()
                    meta = json.loads(row["metadata"] or "{}") if row else {}
                    workspace = meta.get("workspace",{})
                    run = workspace.get("runs",{}).get(ckpt.metadata["workspace_step"])
                    if run is not None and workspace.get("revision") == ckpt.metadata.get("workspace_revision"):
                        run["resources"] = ckpt.metadata["resources"]
                        workspace["live_elapsed_seconds"] = max(workspace.get("live_elapsed_seconds",0),ckpt.metadata.get("runtime_elapsed_seconds") or 0)
                        conn.execute("UPDATE tasks SET metadata=? WHERE task_id=?",(json.dumps(meta,ensure_ascii=False),task_id))
                conn.execute("UPDATE tasks SET last_checkpoint_id=?, updated_at=? WHERE task_id=?",
                             (ckpt.checkpoint_id, time.time(), task_id))
            else:
                conn.execute(
                    "UPDATE tasks SET last_checkpoint_id = ?, current_step = ?, updated_at = ? WHERE task_id = ?",
                    (ckpt.checkpoint_id, ckpt.step, time.time(), task_id),
                )
            conn.commit()
        return ckpt

    def get_checkpoint(self, checkpoint_id: str) -> Optional[Checkpoint]:
        """获取单个检查点。"""
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM checkpoints WHERE checkpoint_id = ?", (checkpoint_id,)).fetchone()
            if row is None:
                return None
            return self._row_to_checkpoint(row)

    def get_latest_checkpoint(self, task_id: str, thread_id: str | None = None) -> Optional[Checkpoint]:
        """获取任务的最新检查点。"""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM checkpoints WHERE task_id = ?" + (" AND thread_id = ?" if thread_id else "") + " ORDER BY rowid DESC LIMIT 1",
                (task_id,thread_id) if thread_id else (task_id,),
            ).fetchone()
            if row is None:
                return None
            return self._row_to_checkpoint(row)

    def list_checkpoints(self, task_id: str, limit: int = 50) -> List[Checkpoint]:
        """列出任务的所有检查点。"""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM checkpoints WHERE task_id = ? ORDER BY rowid DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [self._row_to_checkpoint(row) for row in rows]

    def _row_to_checkpoint(self, row: sqlite3.Row) -> Checkpoint:
        return Checkpoint(
            checkpoint_id=row["checkpoint_id"],
            task_id=row["task_id"],
            thread_id=row["thread_id"] or "",
            step=row["step"] or 0,
            node_name=row["node_name"] or "",
            state=json.loads(row["state"]) if row["state"] else {},
            pending_writes=json.loads(row["pending_writes"]) if row["pending_writes"] else [],
            created_at=row["created_at"],
            metadata=json.loads(row["metadata"]) if row["metadata"] else {},
        )

    # ========================================================================
    # 事件记录
    # ========================================================================

    def record_event(
        self,
        task_id: str,
        event_type: str,
        node_name: str = "",
        step: int = 0,
        data: Optional[Dict[str, Any]] = None,
        duration_ms: Optional[float] = None,
    ) -> ExecutionEvent:
        """记录执行事件。"""
        event = ExecutionEvent(
            task_id=task_id,
            event_type=event_type,
            node_name=node_name,
            step=step,
            data=data or {},
            duration_ms=duration_ms,
        )
        with self._get_conn() as conn:
            conn.execute(
                """INSERT INTO execution_events (event_id, task_id, event_type, node_name, step,
                   timestamp, data, duration_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    event.event_id, event.task_id, event.event_type, event.node_name, event.step,
                    event.timestamp, json.dumps(event.data, ensure_ascii=False), event.duration_ms,
                ),
            )
            conn.commit()
        return event

    def list_events(self, task_id: str, limit: int = 200) -> List[ExecutionEvent]:
        """列出任务的执行事件。"""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM execution_events WHERE task_id = ? ORDER BY timestamp ASC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [
            ExecutionEvent(
                event_id=row["event_id"],
                task_id=row["task_id"],
                event_type=row["event_type"],
                node_name=row["node_name"] or "",
                step=row["step"] or 0,
                timestamp=row["timestamp"],
                data=json.loads(row["data"]) if row["data"] else {},
                duration_ms=row["duration_ms"],
            )
            for row in rows
        ]

    # ========================================================================
    # 清理
    # ========================================================================

    def delete_task(self, task_id: str) -> bool:
        """删除任务及其检查点和事件。"""
        with self._get_conn() as conn:
            conn.execute("DELETE FROM execution_events WHERE task_id = ?", (task_id,))
            conn.execute("DELETE FROM checkpoints WHERE task_id = ?", (task_id,))
            cursor = conn.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))
            conn.commit()
            return cursor.rowcount > 0

    def cleanup_old_tasks(self, days: int = 30) -> int:
        """清理 N 天前的终态任务。"""
        cutoff = time.time() - days * 86400
        with self._get_conn() as conn:
            # 先清理关联数据
            task_ids = [
                row[0] for row in conn.execute(
                    "SELECT task_id FROM tasks WHERE completed_at < ? AND status IN ('completed', 'failed', 'cancelled')",
                    (cutoff,),
                ).fetchall()
            ]
            for tid in task_ids:
                conn.execute("DELETE FROM execution_events WHERE task_id = ?", (tid,))
                conn.execute("DELETE FROM checkpoints WHERE task_id = ?", (tid,))
            cursor = conn.execute(
                "DELETE FROM tasks WHERE completed_at < ? AND status IN ('completed', 'failed', 'cancelled')",
                (cutoff,),
            )
            conn.commit()
            return cursor.rowcount


# 全局单例
_task_manager: Optional[TaskManager] = None


def get_task_manager(db_path: Optional[str] = None) -> TaskManager:
    """获取全局任务管理器单例。"""
    global _task_manager
    if _task_manager is None:
        _task_manager = TaskManager(db_path)
    return _task_manager
