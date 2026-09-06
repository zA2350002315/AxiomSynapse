"""Durable Execution 数据模型。

定义任务状态机、检查点、执行历史等核心数据结构。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Dict, List, Optional


class TaskStatus(str, Enum):
    """任务状态机。

    状态流转：
    pending → running → completed
                   ↘ paused → running
                   ↘ failed
    cancelled → （终态）
    """
    PENDING = "pending"           # 已创建，等待执行
    RUNNING = "running"           # 正在执行
    PAUSED = "paused"             # 已暂停（HITL 中断 / 手动暂停）
    COMPLETED = "completed"       # 成功完成
    FAILED = "failed"             # 执行失败
    CANCELLED = "cancelled"       # 已取消

    @property
    def is_terminal(self) -> bool:
        """是否终态。"""
        return self in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)

    @property
    def can_resume(self) -> bool:
        """是否可以恢复执行。"""
        return self in (TaskStatus.PAUSED, TaskStatus.FAILED, TaskStatus.PENDING)


@dataclass
class Checkpoint:
    """执行检查点。

    每个 super-step（图调度器的一次 tick）产生一个检查点，
    包含完整状态和待提交的写入（pending_writes）。
    """
    checkpoint_id: str = field(default_factory=lambda: f"ckpt_{uuid.uuid4().hex[:12]}")
    task_id: str = ""
    thread_id: str = ""
    step: int = 0                          # 第几步
    node_name: str = ""                    # 当前执行到的节点
    state: Dict[str, Any] = field(default_factory=dict)  # 完整状态快照
    pending_writes: List[Dict[str, Any]] = field(default_factory=list)  # 已完成待提交的写入
    created_at: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ExecutionEvent:
    """执行事件（用于事件溯源和回放）。

    参考 Temporal 的 Event History 模式，将执行过程中的关键事件持久化，
    恢复时可以重放事件重建状态。
    """
    event_id: str = field(default_factory=lambda: f"evt_{uuid.uuid4().hex[:12]}")
    task_id: str = ""
    event_type: str = ""                   # 事件类型：node_start/node_end/tool_call/llm_call/checkpoint/interrupt/error
    node_name: str = ""
    step: int = 0
    timestamp: float = field(default_factory=time.time)
    data: Dict[str, Any] = field(default_factory=dict)  # 事件数据
    duration_ms: Optional[float] = None    # 耗时（毫秒）

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Task:
    """长任务。

    一个 Task 代表一次完整的 durable execution，
    包含任务元数据、当前状态、检查点历史、执行事件历史。
    """
    task_id: str = field(default_factory=lambda: f"task_{uuid.uuid4().hex[:12]}")
    thread_id: str = ""                    # 关联的会话线程 ID
    name: str = ""                         # 任务名称
    description: str = ""                  # 任务描述
    status: TaskStatus = TaskStatus.PENDING
    input: Dict[str, Any] = field(default_factory=dict)   # 任务输入
    output: Optional[Dict[str, Any]] = None                # 任务输出（完成时）
    error: Optional[str] = None             # 错误信息（失败时）
    current_step: int = 0                   # 当前执行步数
    total_steps: int = 0                    # 总步数（预估或实际）
    progress: float = 0.0                   # 进度 0.0-1.0
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None      # 开始执行时间
    completed_at: Optional[float] = None    # 完成时间
    updated_at: float = field(default_factory=time.time)
    last_checkpoint_id: Optional[str] = None  # 最后一个检查点 ID
    pause_reason: Optional[str] = None       # 暂停原因
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Task":
        data = dict(data)
        if "status" in data and isinstance(data["status"], str):
            data["status"] = TaskStatus(data["status"])
        return cls(**data)
