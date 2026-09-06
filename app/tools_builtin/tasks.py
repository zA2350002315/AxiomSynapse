"""tasks.py — 长程任务编排工具。

多步/耗时/可能跨多次会话完成的任务先建任务 → 每步汇报 → 下次 task_resume 续跑。
进度持久化 SQLite，跨会话可恢复。
"""
from __future__ import annotations

import json


def task_create(title: str, goal: str, steps: list) -> str:
    """新建长程任务：title 任务名；goal 目标；steps 有序步骤列表（字符串数组）。
    多步/耗时/可能跨多次会话完成的任务都应该先建任务，便于进度跟踪与续跑。"""
    from app import tasks
    t = tasks.create_task(title, goal, steps)
    return json.dumps({"ok": True, "task": t}, ensure_ascii=False)


def task_status() -> str:
    """查看当前会话关联的任务列表与进度。"""
    from app import tasks
    return tasks.status_text()


def task_progress(task_id: str, done_steps: int, note: str = "") -> str:
    """汇报任务进度：done_steps 为已完成步数（从 1 数），note 说明这步做了什么。"""
    from app import tasks
    t = tasks.update_progress(task_id, done_steps, note)
    if t is None:
        return f"[tasks] 未找到任务 {task_id}"
    return (f"[tasks] 已更新「{t['title']}」进度 {t['done_steps']}/{len(t['plan'])} 步。"
            f"剩余 {len(t['plan']) - t['done_steps']} 步，可继续执行或 task_resume 续跑。")


def task_resume(task_id: str) -> str:
    """续跑任务：返回任务未完成步骤与上次进度，从下一步继续执行。"""
    from app import tasks
    return tasks.resume_text(task_id)


def task_done(task_id: str) -> str:
    """标记任务完成。"""
    from app import tasks
    t = tasks.finish_task(task_id)
    if t is None:
        return f"[tasks] 未找到任务 {task_id}"
    return f"[tasks] 任务「{t['title']}」已标记完成 ✅"
