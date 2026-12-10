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


# ============================================================================
# LLM 调用可靠性：指数退避重试（429 尊重 Retry-After / 5xx / 网络错误）
# ============================================================================
_RETRYABLE_HTTP = (429, 500, 502, 503, 504)
# litellm 异常族中「瞬时可恢复」的类型名（网络断连 / 限流 / 服务端故障 / 超时）
_RETRYABLE_EXC_NAMES = frozenset({
    "APIConnectionError", "APITimeoutError", "RateLimitError",
    "InternalServerError", "ServiceUnavailableError", "Timeout",
    "ConnectionError", "TimeoutError",
})
_MAX_LLM_RETRIES = int(os.environ.get("SA_LLM_MAX_RETRIES", "4"))
_BASE_RETRY_DELAY = 0.5
_MAX_RETRY_DELAY = 8.0
# Retry-After 是服务端**明确指令**，不能套用指数退避的 8s 封顶：provider 要求
# 等 30s 时提前到 8s 重试只会再撞一次 429。封顶只防服务端给出荒谬值（如 3600）。
_MAX_RETRY_AFTER_DELAY = 60.0


def _parse_retry_after(msg: str) -> Optional[float]:
    m = re.search(r"Retry-After:\s*(\d+(?:\.\d+)?)", msg)
    return float(m.group(1)) if m else None


def _exc_signals(exc: BaseException) -> tuple:
    """沿异常链收集结构化信号：``(状态码集合, 类型名集合)``。

    适配器统一以 ``raise LLMError(...) from exc`` 抛出，litellm 原始异常挂在
    ``__cause__`` 上并自带 ``status_code`` 与具体类型——直接读它，不依赖文案。
    """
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
    """429（限流）/5xx/网络错误 → 可重试；其余 4xx（参数/鉴权）不重试。

    判定顺序：**结构化优先**（HTTP 状态码 → litellm 异常类型名），字符串只做兜底。
    纯字符串匹配已咬过一次——"连接" 这类子串曾漏判瞬时网络抖动，导致本可恢复的
    请求被判为 NonRetryableError 直接失败。
    """
    codes, names = _exc_signals(exc)
    if codes:
        return any(c in _RETRYABLE_HTTP for c in codes)
    if names & _RETRYABLE_EXC_NAMES:
        return True
    # 兜底：provider 文案千奇百怪，仅在结构化信号完全缺失时匹配文本
    m = str(exc).lower()
    if ("network error" in m or "connection error" in m or "连接" in m
            or "timeout" in m or "timed out" in m):
        return True
    return any(f"HTTP {code}" in str(exc) for code in _RETRYABLE_HTTP)


async def _chat_with_retry(coro_factory, retries: int) -> Any:
    """指数退避重试包装：429 尊重 Retry-After，其余按 0.5s*2^n 退避。

    非重试错误（4xx 参数/鉴权、明确不可重试）直接以 ``NonRetryableError`` 抛出，
    图节点层（``_execute_node``）不会再重试——避免必败请求反复重试。
    """
    delay = _BASE_RETRY_DELAY
    last_exc: Optional[LLMError] = None
    for attempt in range(retries + 1):
        try:
            return await coro_factory()
        except LLMError as exc:
            if not _is_retryable_llm_error(exc):
                # 4xx 等明确不可重试：升级为非重试错误，节点层直接落错误路径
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
                # 服务端明确指令 → 单列上限（见 _MAX_RETRY_AFTER_DELAY 注释）；
                # 但不低于当前指数退避 floor，避免 Retry-After 给出过小值时过早重试
                wait = min(max(ra, delay), _MAX_RETRY_AFTER_DELAY)
            else:
                wait = min(delay, _MAX_RETRY_DELAY)
            await asyncio.sleep(wait)
            delay = min(delay * 2, _MAX_RETRY_DELAY)
    raise last_exc  # 理论不可达（attempt 到 retries 时已 raise）


async def _call_with_limits(owner: str, call: Callable[[], Awaitable[Any]],
                            messages: Any, options: Dict[str, Any],
                            default_max_output_tokens: Any = None) -> Any:
    from app.security.limits import (
        DailyTokenLimitExceeded, acquire_model_slot, estimate_token_reservation,
        record_daily_token_usage, release_daily_token_reservation,
        release_model_slot, reserve_daily_token_usage,
    )

    slot = acquire_model_slot()
    if slot is False:
        raise NonRetryableError("并发模型调用已达上限，请稍后重试")

    async def _run():
        reservation_id = None
        try:
            reservation_id = await asyncio.to_thread(
                reserve_daily_token_usage,
                owner,
                estimate_token_reservation(
                    messages, options,
                    options.get("max_tokens") or options.get("max_completion_tokens")
                    or default_max_output_tokens),
            )
            try:
                result = await call()
            except BaseException:
                if reservation_id:
                    await asyncio.to_thread(release_daily_token_reservation, reservation_id)
                    reservation_id = None
                raise
            metered = await asyncio.to_thread(
                record_daily_token_usage, owner, getattr(result, "usage", None),
                reservation_id=reservation_id)
            reservation_id = None
            if not metered:
                raise DailyTokenLimitExceeded(
                    "模型服务未返回 Token 用量，今日模型调用已停止")
            return result
        except DailyTokenLimitExceeded as exc:
            raise NonRetryableError(str(exc)) from exc

    task = asyncio.create_task(_run())
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if slot:
            def _release_after_completion(completed):
                try:
                    completed.exception()
                except asyncio.CancelledError:
                    pass
                release_model_slot()
            task.add_done_callback(_release_after_completion)
            slot = None
        raise
    finally:
        if slot:
            release_model_slot()


class LLMRouter:
    """统一多模型路由：按模型名将请求分发到已注册的 BaseLLMAdapter。

    用法::

        router = LLMRouter()
        router.register("deepseek-v4-flash", DeepSeekAdapter(api_key=...))
        router.register("local-scripted", ScriptedLLM(...))
        result = await router.chat(messages, model="deepseek-v4-flash")
    """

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
        from app.security.context import execution_owner
        adapter = self.adapter_for(model)
        _m = model or self._default_model
        _t0 = time.perf_counter()
        owner = execution_owner.get()

        async def _call():
            return await adapter.chat(messages, **kwargs)

        try:
            result = await _call_with_limits(
                owner, lambda: _chat_with_retry(_call, retries), messages, kwargs,
                getattr(adapter, "max_tokens", None))
        except Exception:
            _record_llm(_m, "error", time.perf_counter() - _t0, None)
            raise
        _record_llm(_m, "success", time.perf_counter() - _t0,
                     getattr(result, "usage", None))
        return result

    async def stream_chat(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        on_token: Optional[Callable[[str], None]] = None,
        on_reasoning: Optional[Callable[[str], None]] = None,
        retries: int = _MAX_LLM_RETRIES,
        **kwargs: Any,
    ) -> LLMResult:
        """流式调用（透传 on_token / on_reasoning 增量回调）+ 同样退避重试。

        流式特殊约束：一旦有增量已上抛（content 或 reasoning），失败后**禁止重试**——
        重试会从头重新流式输出，客户端收到整段重复文本（思考亦复读）。仅在尚未输出
        任何增量时（如首包前失败）才允许走退避重试。
        """
        from app.security.context import execution_owner
        adapter = self.adapter_for(model)
        owner = execution_owner.get()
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

        return await _call_with_limits(
            owner, lambda: _chat_with_retry(_call, retries), messages, kwargs,
            getattr(adapter, "max_tokens", None))


# ============================================================================
# 第 3 层：功能节点层（可插拔 Functional Nodes）
# ============================================================================


def _record_llm(model: Optional[str], status: str, duration: float,
                usage: Any) -> None:
    """记录 LLM 调用 Prometheus 指标（未安装 prometheus_client 时静默）。"""
    try:
        from app.metrics import record_llm_call
        record_llm_call(model or "unknown", status, duration, usage)
    except Exception:  # noqa: BLE001
        pass
