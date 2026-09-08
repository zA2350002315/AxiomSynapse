"""
完整体多智能体协作 v2

每个 Agent 是独立、完整的智能体，通过消息总线通信，自主决策何时发言。
"""

from .agent import AgentInstance
from .memory import AgentMemory
from .message_bus import MessageBus
from .session import CollaborationSession
from .speech_scheduler import SpeechScheduler
from .types import (
    AgentRole,
    AgentState,
    CollabMessage,
    MessageType,
    PRESET_ROLES,
    SenderType,
    SessionConfig,
    SessionStatus,
    SpeechPriority,
    SpeechRequest,
    ToolCall,
)

__all__ = [
    "AgentInstance",
    "AgentMemory",
    "MessageBus",
    "CollaborationSession",
    "SpeechScheduler",
    "AgentRole",
    "AgentState",
    "CollabMessage",
    "MessageType",
    "PRESET_ROLES",
    "SenderType",
    "SessionConfig",
    "SessionStatus",
    "SpeechPriority",
    "SpeechRequest",
    "ToolCall",
]
