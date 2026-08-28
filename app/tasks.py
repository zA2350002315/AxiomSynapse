"""长程任务编排（multi-day）：SQLite 任务库 + 进度/续跑语义。

设计：
- 任务 = 目标(goal) + 步骤计划(plan) + 进度(done_steps) + 状态(status)；
- agent 接多步/耗时任务时先 task_create 建任务，每完成一步 task_progress 汇报，
  跨天/重启后续跑用 task_resume（注入"已完成 N/M 步，下一步是…"）；
- 任务与 thread 关联（thread_id），重启后任务表仍在 → 长程任务可续。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

DB_PATH = Path(__file__).resolve().parents[1] / "tasks.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    goal        TEXT NOT NULL,
    plan        TEXT NOT NULL,        -- JSON: 步骤列表
    done_steps  INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'active',   -- active / done / paused
    thread_id   TEXT NOT NULL DEFAULT '',
    last_note   TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
"""


def _conn(db_path: Optional[str | Path] = None) -> sqlite3.Connection:
    return sqlite3.connect(str(db_path or DB_PATH), timeout=10)


def _init(db_path: str | Path = DB_PATH) -> None:
    with _conn(db_path) as c:
        c.executescript(SCHEMA)


_init()


# ---------- 写 ----------

def create_task(title: str, goal: str, steps: List[str], thread_id: str = "") -> Dict[str, Any]:
    """新建任务。steps 为有序步骤列表。"""
    title = (title or "").strip()[:80] or "未命名任务"
    goal = (goal or "").strip()
    steps = [str(s).strip() for s in (steps or []) if str(s).strip()]
    tid = "task-" + uuid.uuid4().hex[:10]
    now = time.time()
    with _conn() as c:
        c.execute(
            "INSERT INTO tasks (id, title, goal, plan, done_steps, status, thread_id, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, title, goal, json.dumps(steps, ensure_ascii=False), 0, "active", thread_id or "", now, now),
        )
    return get_task(tid)


def update_progress(task_id: str, done_steps: Optional[int] = None, note: str = "") -> Optional[Dict[str, Any]]:
    """更新进度：done_steps 为已完成步数（None=不变），note 为进度说明。"""
    with _conn() as c:
        row = c.execute("SELECT plan, done_steps FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return None
        plan = json.loads(row[0])
        cur = row[1]
        new_done = cur if done_steps is None else max(0, min(int(done_steps), len(plan)))
        c.execute(
            "UPDATE tasks SET done_steps = ?, last_note = ?, updated_at = ? WHERE id = ?",
            (new_done, (note or "")[:500], time.time(), task_id),
        )
    return get_task(task_id)


def finish_task(task_id: str) -> Optional[Dict[str, Any]]:
    with _conn() as c:
        c.execute("UPDATE tasks SET status = 'done', done_steps = 0, updated_at = ? WHERE id = ?",
                  (time.time(), task_id))
    return get_task(task_id)


def delete_task(task_id: str) -> bool:
    with _conn() as c:
        cur = c.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cur.rowcount > 0


# ---------- 读 ----------

def get_task(task_id: str) -> Optional[Dict[str, Any]]:
    with _conn() as c:
        row = c.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row(row) if row else None


def list_tasks(thread_id: str = "", status: str = "") -> List[Dict[str, Any]]:
    q, args = "SELECT * FROM tasks WHERE 1=1", []
    if thread_id:
        q += " AND thread_id = ?"
        args.append(thread_id)
    if status:
        q += " AND status = ?"
        args.append(status)
    q += " ORDER BY updated_at DESC LIMIT 50"
    with _conn() as c:
        rows = c.execute(q, args).fetchall()
    return [_row(r) for r in rows]


def _row(r) -> Dict[str, Any]:
    return {
        "id": r[0], "title": r[1], "goal": r[2],
        "plan": json.loads(r[3]), "done_steps": int(r[4]),
        "status": r[5], "thread_id": r[6], "last_note": r[7],
        "created_at": r[8], "updated_at": r[9],
    }


# ---------- 注入文本（给 LLM 的续跑/状态摘要） ----------

def resume_text(task_id: str) -> str:
    """续跑注入：已完成 N/M 步 + 下一步。任务不存在返回错误说明。"""
    t = get_task(task_id)
    if t is None:
        return f"[tasks] 未找到任务 {task_id}，先 task_status 查看可用任务。"
    if t["status"] == "done":
        return f"[tasks] 任务「{t['title']}」已完成，无需续跑。"
    total = len(t["plan"])
    done = t["done_steps"]
    lines = [f"[任务续跑] 「{t['title']}」：已完成 {done}/{total} 步，当前状态：{t['status']}"]
    if t["last_note"]:
        lines.append(f"上次进度说明：{t['last_note']}")
    if t["goal"]:
        lines.append(f"目标：{t['goal']}")
    remaining = t["plan"][done:]
    if remaining:
        lines.append("剩余步骤：")
        lines += [f"  {i + done + 1}. {s}" for i, s in enumerate(remaining)]
    else:
        lines.append("剩余步骤：无（可 task_done 收尾）")
    lines.append("请从下一步继续执行；每完成一步用 task_progress 更新进度。")
    return "\n".join(lines)


def status_text(thread_id: str = "") -> str:
    """任务状态摘要（供 task_status 工具返回）。"""
    items = list_tasks(thread_id=thread_id)
    if not items:
        return "[tasks] 暂无任务。接多步/耗时任务时可先 task_create 建任务，便于跨会话续跑。"
    lines = ["[任务列表]"]
    for t in items[:10]:
        total = len(t["plan"])
        mark = "✅" if t["status"] == "done" else ("⏸" if t["status"] == "paused" else "▶")
        lines.append(f"  {mark} {t['id']} 「{t['title']}」 {t['done_steps']}/{total} 步 ({t['status']})")
        if t["goal"]:
            lines.append(f"     目标：{t['goal'][:60]}")
    return "\n".join(lines)
