"""AxiomSynapse · LLM 调用抽象门面（已按协议拆分至 llm_base / llm_openai / llm_claude / llm_router）。"""
from __future__ import annotations

import asyncio  # noqa: F401 - 供测试 monkeypatch.setattr("synapse_agent.llm.asyncio.sleep", ...) 定位
import os  # noqa: F401
import time  # noqa: F401 - 供测试 monkeypatch.setattr(llm.time, "sleep", ...) 定位

from .core import LLMError, NonRetryableError  # noqa: F401
from .llm_base import (  # noqa: F401
    BaseLLMAdapter,
    LLMResult,
    _LITELLM_READY,
    _REASONING_FALLBACK,
    _REASONING_MODEL_HINTS,
    _dump_400,
    _ensure_tool_call_ids,
    _litellm_mod,
    _normalize_usage,
    _objget,
    _requires_completion_tokens,
    _resp_to_dict,
)
from .llm_openai import (  # noqa: F401
    DeepSeekAdapter,
    GLMAdapter,
    OpenAIAdapter,
    OpenAICompatibleAdapter,
    QwenAdapter,
)
from .llm_claude import ClaudeAdapter  # noqa: F401
from .llm_router import (  # noqa: F401
    LLMRouter,
    _BASE_RETRY_DELAY,
    _MAX_LLM_RETRIES,
    _MAX_RETRY_AFTER_DELAY,
    _MAX_RETRY_DELAY,
    _RETRYABLE_EXC_NAMES,
    _RETRYABLE_HTTP,
    _call_with_limits,
    _chat_with_retry,
    _exc_signals,
    _is_retryable_llm_error,
    _parse_retry_after,
    _record_llm,
)

__all__ = [
    "LLMError",
    "NonRetryableError",
    "LLMResult",
    "BaseLLMAdapter",
    "OpenAICompatibleAdapter",
    "DeepSeekAdapter",
    "OpenAIAdapter",
    "GLMAdapter",
    "QwenAdapter",
    "ClaudeAdapter",
    "LLMRouter",
]
