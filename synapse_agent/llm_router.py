"""AxiomSynapse · LLM 路由器、指数退避重试与限流守卫。"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .core import LLMError, NonRetryableError
from .llm_base import BaseLLMAdapter, LLMResult

logger = logging.getLogger(__name__)

_RETRYABLE_HTTP = (429, 500, 502, 503, 504)
_RETRYABLE_EXC_NAMES = frozenset({
    "APIConnectionError", "APITimeoutError", "RateLimitError",
    "InternalServerError", "ServiceUnavailableError", "Timeout",
    "ConnectionError", "TimeoutError",
})
_MAX_LLM_RETRIES = int(os.environ.get("SA_LLM_MAX_RETRIES", "4"))
_BASE_RETRY_DELAY = 0.5
_MAX_RETRY_DELAY = 8.0
_MAX_RETRY_AFTER_DELAY = 60.0

def _parse_retry_after(msg: str) -> Optional[float]:
    m = re.search(r"Retry-After:\s*(\d+(?:\.\d+)?)", msg)
    return float(m.group(1)) if m else None

def _exc_signals(exc: BaseException) -> tuple:
    """沿异常链收集结构化信号：``(状态码集合, 类型名集合)``。"""
    codes: set = set()
    names: set = set()
    cur: Optional[BaseException] = exc
    seen = 0
    while cur is not None and seen < 6:
        code = getattr(cur, "status_code", None)
        if isinstance(code, int):
            codes.add(code)
        names.add(type(cur).__name__)
        cur = cur.__cause__ or cur.__context__
        seen += 1
    return codes, names

def _is_retryable_llm_error(exc: LLMError) -> bool:
    """429（限流）/5xx/网络错误 → 可重试；其余 4xx（参数/鉴权）不重试。"""
    codes, names = _exc_signals(exc)
    if codes:
        return any(c in _RETRYABLE_HTTP for c in codes)
    if names & _RETRYABLE_EXC_NAMES:
        return True
    m = str(exc).lower()
    if ("network error" in m or "connection error" in m or "连接" in m
            or "timeout" in m or "timed out" in m):
        return True
    return any(f"HTTP {code}" in str(exc) for code in _RETRYABLE_HTTP)

async def _chat_with_retry(coro_factory, retries: int) -> Any:
    """指数退避重试包装：429 尊重 Retry-After，其余按 0.5s*2^n 退避。"""
    delay = _BASE_RETRY_DELAY
    last_exc: Optional[LLMError] = None
    for attempt in range(retries + 1):
        try:
            return await coro_factory()
        except LLMError as exc:
            if not _is_retryable_llm_error(exc):
                raise NonRetryableError(f"{type(exc).__name__}: {exc}") from exc
            if attempt >= retries:
                raise
            last_exc = exc
            ra = _parse_retry_after(str(exc))
            cause = exc.__cause__
            if ra is None and cause is not None:
                headers = getattr(cause, "headers", None) or {}
                try:
                    ra = float(headers.get("Retry-After") or headers.get("retry-after"))
                except (TypeError, ValueError):
                    pass
            if ra is not None:
                wait = min(max(ra, delay), _MAX_RETRY_AFTER_DELAY)
            else:
                wait = min(delay, _MAX_RETRY_DELAY)
            await asyncio.sleep(wait)
            delay = min(delay * 2, _MAX_RETRY_DELAY)
    raise last_exc  # 理论不可达（attempt 到 retries 时已 raise）

class LLMRouter:
    """统一多模型路由：按模型名将请求分发到已注册的 BaseLLMAdapter。"""

    def __init__(self, default_model: Optional[str] = None) -> None:
        self._adapters: Dict[str, BaseLLMAdapter] = {}
        self._default_model = default_model

    def register(self, model: str, adapter: BaseLLMAdapter, *, make_default: bool = False) -> None:
        if not isinstance(adapter, BaseLLMAdapter):
            raise TypeError(f"adapter must be a BaseLLMAdapter, got {type(adapter).__name__}")
        self._adapters[model] = adapter
        if make_default or (self._default_model is None and len(self._adapters) == 1):
            self._default_model = model

    def unregister(self, model: str) -> None:
        self._adapters.pop(model, None)
        if self._default_model == model:
            self._default_model = next(iter(self._adapters), None)

    def available_models(self) -> List[str]:
        return list(self._adapters)

    def adapter_for(self, model: Optional[str] = None) -> BaseLLMAdapter:
        name = model or self._default_model
        if name is None or name not in self._adapters:
            raise LLMError(f"No adapter registered for model '{name}'")
        return self._adapters[name]

    async def chat(self, messages: List[Dict[str, Any]], model: Optional[str] = None,
                   retries: int = _MAX_LLM_RETRIES, **kwargs: Any) -> LLMResult:
        """统一调用：429/5xx/网络错误 → 指数退避重试（最多 retries 次）。"""
        adapter = self.adapter_for(model)

        async def _call():
            return await adapter.chat(messages, **kwargs)

        return await _chat_with_retry(_call, retries)

    async def stream_chat(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        on_token: Optional[Callable[[str], None]] = None,
        on_reasoning: Optional[Callable[[str], None]] = None,
        retries: int = _MAX_LLM_RETRIES,
        **kwargs: Any,
    ) -> LLMResult:
        """流式调用（透传 on_token / on_reasoning 增量回调）+ 同样退避重试。"""
        adapter = self.adapter_for(model)
        emitted = {"v": False}

        def _guarded(tok: str) -> None:
            emitted["v"] = True
            on_token(tok)

        def _guarded_r(tok: str) -> None:
            emitted["v"] = True
            on_reasoning(tok)

        async def _call():
            try:
                return await adapter.stream_chat(
                    messages,
                    on_token=_guarded if on_token else None,
                    on_reasoning=_guarded_r if on_reasoning else None,
                    **kwargs)
            except LLMError:
                if (on_token is not None or on_reasoning is not None) and emitted["v"]:
                    raise NonRetryableError(
                        "stream partially emitted; retry would duplicate output") from None
                raise

        return await _chat_with_retry(_call, retries)
