"""多智能体协作模块

提供实时多Agent协作能力：
- CollaborationEngine: 协作引擎核心（会话管理/消息分发/生命周期）
- SharedContext: 共享上下文（消息历史/任务列表/Agent列表）
- AgentPool: Agent池管理（创建/销毁/状态/任务执行）
- MessageRouter: 消息路由（@提及解析/触发Agent响应）
- LeaderOrchestrator: Leader编排（任务分解/分配/汇总）

使用示例::

    from app.collaboration import engine

    # 创建会话
    session = engine.create_session("帮我分析市场机会")

    # 开始协作（异步，结果通过WebSocket实时推送）
    await engine.start_collaboration(session.session_id)

    # 用户发送消息
    await engine.send_user_message(session.session_id, "我觉得应该重点关注Z世代")
"""

from .engine import CollaborationEngine, engine
from .shared_context import SharedContext
from .agent_pool import AgentPool
from .message_router import MessageRouter
from .leader import LeaderOrchestrator
from .types import (
    AgentState, TaskState, MessageType,
    AgentRole, AgentInstance, CollabMessage, CollabTask,
    PRESET_ROLES,
)

__all__ = [
    "CollaborationEngine",
    "engine",
    "SharedContext",
    "AgentPool",
    "MessageRouter",
    "LeaderOrchestrator",
    "AgentState",
    "TaskState",
    "MessageType",
    "AgentRole",
    "AgentInstance",
    "CollabMessage",
    "CollabTask",
    "PRESET_ROLES",
]
