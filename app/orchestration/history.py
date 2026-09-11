"""多智能体编排历史存储。

管理编排任务的运行历史，支持列表、详情、删除。
使用 SQLite 持久化。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple


class OrchestrationHistory:
    """编排历史管理器。"""

    def __init__(self, db_path: Optional[str] = None):
        from app.storage import db_path as _resolve
        self.db_path = db_path or str(_resolve("orchestration_history"))
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._get_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history (
                    id TEXT PRIMARY KEY,
                    task TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    roles TEXT,
                    final_answer TEXT,
                    errors TEXT,
                    step_count INTEGER DEFAULT 0,
                    steps TEXT,
                    status TEXT DEFAULT 'completed',
                    error_message TEXT,
                    duration_ms REAL,
                    created_at REAL NOT NULL,
                    metadata TEXT
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_history_mode ON history(mode)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_history_created ON history(created_at)")
            conn.commit()

    def save(
        self,
        task: str,
        mode: str,
        roles: List[str],
        final_answer: Optional[str] = None,
        errors: Optional[List[str]] = None,
        step_count: int = 0,
        steps: Optional[List[Dict[str, Any]]] = None,
        status: str = "completed",
        error_message: Optional[str] = None,
        duration_ms: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """保存编排运行记录。

        Returns:
            记录 ID
        """
        record_id = f"orch_{uuid.uuid4().hex[:12]}"
        with self._get_conn() as conn:
            conn.execute(
                """INSERT INTO history (id, task, mode, roles, final_answer, errors,
                   step_count, steps, status, error_message, duration_ms, created_at, metadata)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record_id, task, mode, json.dumps(roles, ensure_ascii=False),
                    final_answer, json.dumps(errors or [], ensure_ascii=False),
                    step_count, json.dumps(steps or [], ensure_ascii=False),
                    status, error_message, duration_ms, time.time(),
                    json.dumps(metadata or {}, ensure_ascii=False),
                ),
            )
            conn.commit()
        return record_id

    def get(self, record_id: str) -> Optional[Dict[str, Any]]:
        """获取单条记录。"""
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM history WHERE id = ?", (record_id,)).fetchone()
            if row is None:
                return None
            return self._row_to_dict(row)

    def list(
        self,
        mode: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        q: str = "",
    ) -> Tuple[List[Dict[str, Any]], int]:
        """列出记录（支持分页、模式过滤、搜索）。

        Returns:
            (records, total)
        """
        conditions = []
        params = []
        if mode:
            conditions.append("mode = ?")
            params.append(mode)
        if q:
            conditions.append("(task LIKE ? OR final_answer LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%"])

        where = " WHERE " + " AND ".join(conditions) if conditions else ""

        with self._get_conn() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM history{where}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM history{where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                params + [page_size, (page - 1) * page_size],
            ).fetchall()

        records = [self._row_to_dict(row) for row in rows]
        return records, total

    def delete(self, record_id: str) -> bool:
        """删除记录。"""
        with self._get_conn() as conn:
            cursor = conn.execute("DELETE FROM history WHERE id = ?", (record_id,))
            conn.commit()
            return cursor.rowcount > 0

    def cleanup(self, days: int = 30) -> int:
        """清理 N 天前的记录。"""
        cutoff = time.time() - days * 86400
        with self._get_conn() as conn:
            cursor = conn.execute("DELETE FROM history WHERE created_at < ?", (cutoff,))
            conn.commit()
            return cursor.rowcount

    def _row_to_dict(self, row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "task": row["task"],
            "mode": row["mode"],
            "roles": json.loads(row["roles"]) if row["roles"] else [],
            "final_answer": row["final_answer"],
            "errors": json.loads(row["errors"]) if row["errors"] else [],
            "step_count": row["step_count"] or 0,
            "steps": json.loads(row["steps"]) if row["steps"] else [],
            "status": row["status"],
            "error_message": row["error_message"],
            "duration_ms": row["duration_ms"],
            "created_at": row["created_at"],
            "metadata": json.loads(row["metadata"]) if row["metadata"] else {},
        }


# 全局单例
_history: Optional[OrchestrationHistory] = None


def get_orchestration_history(db_path: Optional[str] = None) -> OrchestrationHistory:
    """获取全局编排历史管理器单例。"""
    global _history
    if _history is None:
        _history = OrchestrationHistory(db_path)
    return _history
