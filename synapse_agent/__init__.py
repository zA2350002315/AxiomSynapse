"""SynapseAxiom — 纯异步「状态-突触」图驱动 Agent 框架（包导出面）。

从本包导出的全部公共 API；保持 ``from synapse_agent import X`` 单文件兼容。
"""
from .core import (
    END,
    EdgeConflictError,
    InterruptSignal,
    LLMError,
    MaxStepsExceededError,
    NodeNotFoundError,
    InvalidNodeResultError,
    SynapseError,
    SynapseGraph,
    SynapseState,
)
from .tools import ToolCall, ToolRegistry, ToolResult, ToolSpec
from .llm import (
    BaseLLMAdapter,
    DeepSeekAdapter,
    OpenAICompatibleAdapter,
    OpenAIAdapter,
    ClaudeAdapter,
    GLMAdapter,
    QwenAdapter,
    LLMRouter,
    LLMResult,
)
from .nodes import CoTProcessor, ContextCompressor, HumanApprovalNode, JSONFixerNode
from .checkpoint import (
    BaseCheckpointSaver,
    MemoryCheckpointSaver,
    RedisCheckpointSaver,
    SQLiteCheckpointSaver,
)
from .tracer import BaseSpanExporter, GraphTracer, OtlpHttpExporter
from .storage import (
    BaseMemoryStore,
    BaseTranscriptStore,
)

__version__ = "2.0.0"

__all__ = [
    "END",
    "SynapseError",
    "MaxStepsExceededError",
    "NodeNotFoundError",
    "InvalidNodeResultError",
    "EdgeConflictError",
    "LLMError",
    "InterruptSignal",
    "SynapseState",
    "SynapseGraph",
    "ToolSpec",
    "ToolResult",
    "ToolCall",
    "ToolRegistry",
    "LLMResult",
    "BaseLLMAdapter",
    "DeepSeekAdapter",
    "OpenAICompatibleAdapter",
    "OpenAIAdapter",
    "ClaudeAdapter",
    "GLMAdapter",
    "QwenAdapter",
    "LLMRouter",
    "ContextCompressor",
    "CoTProcessor",
    "JSONFixerNode",
    "HumanApprovalNode",
    "BaseCheckpointSaver",
    "MemoryCheckpointSaver",
    "SQLiteCheckpointSaver",
    "RedisCheckpointSaver",
    "BaseSpanExporter",
    "OtlpHttpExporter",
    "GraphTracer",
    "BaseMemoryStore",
    "BaseTranscriptStore",
]
