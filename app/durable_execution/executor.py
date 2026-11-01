"""Durable Execution 后台任务执行器。

负责任务的后台执行、崩溃恢复、从检查点恢复。
使用 asyncio 协程池，支持并发执行多个任务。
HTTP 连接关闭后任务继续在后台运行，结果持久化。
"""
from __future__ import annotations

import asyncio
import traceback
from typing import Any, Callable, Dict, Optional, Set

from .models import Task, TaskStatus
from .task_manager import TaskManager, get_task_manager


class TaskExecutor:
    """后台任务执行器。

    核心能力：
    - 提交任务到后台执行
    - 任务状态自动持久化
    - 崩溃后自动恢复未完成任务
    - 从检查点恢复执行
    - 任务取消支持
    - 并发控制
    """

    def __init__(
        self,
        task_manager: Optional[TaskManager] = None,
        max_concurrent: int = 4,
    ):
        self.tm = task_manager or get_task_manager()
        self.max_concurrent = max_concurrent
        self._running_tasks: Dict[str, asyncio.Task] = {}
        self._cancelled_tasks: Set[str] = set()
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._resume_handler: Optional[Callable] = None
        self._exec_handler: Optional[Callable] = None

    def set_exec_handler(self, handler: Callable):
        """设置任务执行处理器。

        handler 签名：async def handler(task: Task, checkpoint: Optional[Checkpoint]) -> Dict[str, Any]
        接收任务和可选的恢复检查点，返回任务输出。
        """
        self._exec_handler = handler

    def set_resume_handler(self, handler: Callable):
        """设置任务恢复处理器（从检查点恢复时调用）。

        handler 签名：async def handler(task: Task, checkpoint: Checkpoint) -> Dict[str, Any]
        """
        self._resume_handler = handler

    async def submit_task(
        self,
        name: str,
        input_data: Dict[str, Any],
        thread_id: str = "",
        description: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Task:
        """提交新任务到后台执行。

        立即返回 Task 对象，任务在后台协程中执行。
        HTTP 连接关闭后任务继续运行。
        """
        from app.security.context import execution_role, execution_owner
        metadata = {k: v for k, v in (metadata or {}).items() if k not in ("approval_decision", "approval_note")}
        metadata.pop("workspace", None)
        if "workspace_plan" in input_data:
            from .workspace import TaskPlan, initial_workspace
            from app.sandbox import _workdir
            metadata["workspace"] = initial_workspace(TaskPlan.model_validate(input_data["workspace_plan"]), str(_workdir()))
        metadata.update(auth_role=execution_role.get(), owner_id=execution_owner.get())
        task = self.tm.create_task(
            name=name,
            input=input_data,
            thread_id=thread_id,
            description=description,
            metadata=metadata,
        )
        if "workspace" in metadata:
            task.total_steps = len(metadata["workspace"]["plan"]["steps"])
            self.tm.update_progress(task.task_id, 0, 0, task.total_steps)
        # 启动后台执行
        self._schedule(task.task_id)
        return task

    def _schedule(self, task_id):
        if task_id in self._running_tasks:
            return
        task = asyncio.create_task(self._run_task(task_id))
        self._running_tasks[task_id] = task
        def finished(done):
            if self._running_tasks.get(task_id) is done:
                self._running_tasks.pop(task_id, None)
            self._cancelled_tasks.discard(task_id)
        task.add_done_callback(finished)

    async def _run_task(self, task_id: str):
        """在后台执行任务。"""

        async with self._semaphore:
            try:
                if task_id in self._cancelled_tasks:
                    await asyncio.to_thread(self.tm.cancel_task, task_id)
                    return
                # SQLite can wait for another writer; keep that wait off the graph loop.
                task = await asyncio.to_thread(self.tm.start_task, task_id)
                if task is None:
                    return
                await asyncio.to_thread(self.tm.record_event, task_id, "task_start", data={"input": task.input})
                if self._exec_handler is None:
                    raise RuntimeError("未设置任务执行处理器 (set_exec_handler)")

                # 检查是否有可恢复的检查点
                checkpoint = await asyncio.to_thread(self.tm.get_latest_checkpoint, task_id)
                if checkpoint:
                    # 从检查点恢复
                    await asyncio.to_thread(self.tm.record_event, task_id, "resume_from_checkpoint", data={"checkpoint_id": checkpoint.checkpoint_id})
                    if self._resume_handler:
                        output = await self._resume_handler(task, checkpoint)
                    else:
                        output = await self._exec_handler(task, checkpoint)
                else:
                    # 正常执行
                    output = await self._exec_handler(task, None)

                # 标记完成
                if isinstance(output, dict) and output.get("pending"):
                    await asyncio.to_thread(self.tm.pause_task, task_id, output.get("pause_reason", "human_approval"))
                    return
                if isinstance(output, dict) and output.get("error"):
                    raise RuntimeError(str(output["error"]))
                completed = await asyncio.to_thread(self.tm.complete_task, task_id, output)
                if completed:
                    await asyncio.to_thread(self.tm.record_event, task_id, "task_complete", data={"output_keys": list(output.keys()) if isinstance(output, dict) else []})

            except asyncio.CancelledError:
                await asyncio.to_thread(self.tm.cancel_task, task_id)
                await asyncio.to_thread(self.tm.record_event, task_id, "task_cancelled")
                raise
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                await asyncio.to_thread(self.tm.fail_task, task_id, error_msg)
                await asyncio.to_thread(self.tm.record_event,
                    task_id, "task_error",
                    data={"error": error_msg, "traceback": traceback.format_exc()},
                )
            finally:
                self._cancelled_tasks.discard(task_id)

    async def resume_task(self, task_id: str, decision=None, note=None) -> Optional[Task]:
        """恢复暂停或失败的任务。

        从最后一个检查点恢复执行。
        """
        task = self.tm.get_task(task_id)
        if task is None or not task.status.can_resume or task_id in self._running_tasks:
            return None

        if decision is not None and decision not in ("approve", "reject"):
            raise ValueError("decision 必须是 approve 或 reject")
        metadata = {**task.metadata, "approval_decision": decision, "approval_note": note}
        if "workspace" in metadata:
            from .steering import pending_intents
            from .workspace import TaskWorkspace
            def resume(current, workspace):
                if not current.status.can_resume or pending_intents(workspace):
                    return False, {}
                if current.pause_reason == "human_approval" and decision is None:
                    return False, {}
                current.metadata.update(approval_decision=decision, approval_note=note)
                workspace["pause_requested"] = False
                workspace["manual_pause_requested"] = False
                return True, {"status":TaskStatus.PENDING.value,"error":None}
            if not TaskWorkspace(self.tm).mutate(task_id,resume):
                return None
        else:
            self.tm._update_task(task_id, status=TaskStatus.PENDING.value, error=None, metadata=metadata)
        self._schedule(task_id)
        return self.tm.get_task(task_id)

    def cancel_task(self, task_id: str) -> bool:
        """取消正在运行的任务。"""
        if self.tm.cancel_task(task_id) is None:
            return False
        self._cancelled_tasks.add(task_id)
        # Only cancel the coroutine after the durable transition actually won.
        async_task = self._running_tasks.get(task_id)
        if async_task:
            async_task.cancel()
        else:
            self._cancelled_tasks.discard(task_id)
        return True

    async def recover_on_startup(self) -> int:
        """启动时恢复未完成的任务。

        扫描所有非终态任务，将 RUNNING 状态的任务重置为 PENDING（因为进程重启了），
        然后重新提交执行。

        Returns:
            恢复的任务数量
        """
        tasks = await asyncio.to_thread(self.tm.list_recoverable_tasks)
        recovered = 0
        for task in tasks:
            if task.task_id in self._running_tasks:
                continue
            if task.status == TaskStatus.RUNNING:
                # 进程重启后，RUNNING 任务实际上已经中断，重置为 PENDING
                await asyncio.to_thread(self.tm._update_task, task.task_id, status=TaskStatus.PENDING.value)
                await asyncio.to_thread(self.tm.record_event, task.task_id, "recover_on_startup", data={"reason": "process_restart"})
                self._schedule(task.task_id)
                recovered += 1
            elif task.status == TaskStatus.PENDING:
                self._schedule(task.task_id)
                recovered += 1
        return recovered

    def get_running_count(self) -> int:
        """获取当前运行中的任务数。"""
        return len(self._running_tasks)

    def get_task_status(self, task_id: str) -> Optional[Task]:
        """获取任务状态。"""
        return self.tm.get_task(task_id)


# 全局单例
_executor: Optional[TaskExecutor] = None


def get_task_executor(max_concurrent: int = 4) -> TaskExecutor:
    """获取全局任务执行器单例。"""
    global _executor
    if _executor is None:
        _executor = TaskExecutor(max_concurrent=max_concurrent)
    return _executor
