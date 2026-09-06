"""Durable Execution（持久化执行）模块。

提供长任务的持久化执行、崩溃恢复、从检查点恢复能力。

核心概念：
- Task：长任务，有完整的状态机（pending/running/paused/completed/failed/cancelled）
- Checkpoint：每个执行步骤的状态快照，包含 pending_writes
- ExecutionEvent：执行事件（事件溯源），用于回放和调试
- TaskExecutor：后台任务执行器，HTTP 连接关闭后继续运行

使用方式：
1. 设置执行处理器：executor.set_exec_handler(your_async_handler)
2. 提交任务：task = await executor.submit_task(name, input_data)
3. 查询状态：task = executor.get_task_status(task.task_id)
4. 恢复任务：await executor.resume_task(task_id)
5. 启动恢复：await executor.recover_on_startup()
"""
from .models import Task, TaskStatus, Checkpoint, ExecutionEvent
from .task_manager import TaskManager, get_task_manager
from .executor import TaskExecutor, get_task_executor

__all__ = [
    "Task",
    "TaskStatus",
    "Checkpoint",
    "ExecutionEvent",
    "TaskManager",
    "get_task_manager",
    "TaskExecutor",
    "get_task_executor",
]
