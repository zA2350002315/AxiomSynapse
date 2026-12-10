"""AxiomSynapse · OpenAI 兼容协议适配器（OpenAI / DeepSeek / GLM / Qwen）。"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from .core import LLMError, NonRetryableError
from .llm_base import (
    BaseLLMAdapter,
    LLMResult,
    _REASONING_FALLBACK,
    _dump_400,
    _ensure_tool_call_ids,
    _normalize_usage,
    _objget,
    _requires_completion_tokens,
    _resolve_litellm_mod,
    _resp_to_dict,
)

logger = logging.getLogger(__name__)


class OpenAICompatibleAdapter(BaseLLMAdapter):
    """OpenAI /chat/completions 兼容协议通用适配器。

    传输内核为 litellm：请求变换/响应归一/provider 怪癖（tool_call id、reasoning
    字段、usage 缓存 token 等）由其兼容矩阵兜底。

    引擎侧协议卫生（normalize_input 配对清洗 / reasoning 回传规则）独立于内核
    生效——两层防御。子类仅需覆写默认 ``base_url`` / ``model``。
    """

    def __init__(
        self,
        api_key: str,
        *,
        # 默认模型不在此硬编码：调用方必须显式给出模型（来源为 models.json 配置）。
        model: Optional[str] = None,
        base_url: str = "https://api.deepseek.com/v1",
        timeout: float = float(os.environ.get("SA_LLM_TIMEOUT", "180")),
        temperature: float = 0.2,
        max_tokens: int = int(os.environ.get("SA_MAX_TOKENS", "128000")),
        reasoning: Optional[bool] = None,
        top_p: Optional[float] = None,
        extra_body: Optional[Dict[str, Any]] = None,
        wire_api: str = "chat",
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.temperature = temperature
        self.max_tokens = max_tokens
        self._reasoning = reasoning
        self.top_p = top_p
        self._extra_body = extra_body
        self.wire_api = wire_api
        _b = (self.base_url or '').lower()
        self._merge_system_to_head = "127.0.0.1" in _b or "localhost" in _b

    _PROVIDER_PREFIXES = (
        "openrouter/", "openai/", "anthropic/", "gemini/", "deepseek/", "groq/",
        "mistral/", "xai/", "fireworks_ai/", "together_ai/", "zhipuai/", "dashscope/",
        "moonshot/", "perplexity/", "vertex_ai/", "bedrock/",
    )

    def _litellm_model(self, model: Optional[str] = None) -> str:
        """把 (base_url, model) 映射为 litellm 模型串。

        已带 provider 前缀的直接透传；否则按 base_url 归类到 litellm 原生
        handler（deepseek/openrouter/openai），其余 OpenAI 兼容端点走通用
        ``openai/`` 前缀 + api_base 透传（litellm 内置 OpenAI 兼容通道）。
        """
        m = str(model or self.model)
        if self.wire_api == "responses":
            return f"openai/responses/{m.removeprefix('openai/').removeprefix('responses/')}"
        if m.startswith(self._PROVIDER_PREFIXES):
            return m
        base = (self.base_url or "").lower()
        if "openrouter" in base:
            return f"openrouter/{m}"
        if "deepseek" in base:
            return f"deepseek/{m}"
        if "openai.com" in base:
            return f"openai/{m}"
        return f"openai/{m}"

    def _request_timeout(self):
        """分段超时：连接/写/池快速失败；read 限制相邻字节的最大间隔，
        僵死连接在 read 上限内断开，避免一条死连接空等整体 timeout（可长达数百秒）。"""
        try:
            import httpx
            import os
            read_cap = float(os.getenv("SA_LLM_READ_TIMEOUT", "180"))
            return httpx.Timeout(connect=15, read=read_cap, write=60, pool=30)
        except Exception:
            return self.timeout

    def _completion_with_token_compat(self, litellm, params, *, stream=False):
        def request(options):
            response = litellm.completion(**options)
            if not stream:
                return response
            iterator = iter(response)
            first = next(iterator, None)
            return itertools.chain(() if first is None else (first,), iterator)

        try:
            return request(params)
        except Exception as exc:
            if (getattr(exc, "status_code", None) != 400 or "max_tokens" not in params
                    or not _requires_completion_tokens(str(exc))):
                raise
            updated = dict(params)
            updated["max_completion_tokens"] = updated.pop("max_tokens")
            return request(updated)

    def _post(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """litellm 内核：请求变换/响应归一/重试与怪癖兼容全部交其兼容矩阵。"""
        litellm = _resolve_litellm_mod()
        params: Dict[str, Any] = dict(
            model=self._litellm_model(payload.get("model")),
            messages=payload["messages"],
            temperature=payload.get("temperature"),
            max_tokens=payload.get("max_tokens"),
            top_p=payload.get("top_p"),
            api_base=self.base_url,
            api_key=self.api_key,
            timeout=self._request_timeout(),
            num_retries=0,  # 重试由 LLMRouter 处理，litellm 不叠加
        )
        if payload.get("tools"):
            params["tools"] = payload["tools"]
        try:
            if payload.get("extra_body"):
                params["extra_body"] = payload["extra_body"]
            resp = self._completion_with_token_compat(litellm, params)
            return _resp_to_dict(resp)
        except Exception as exc:  # noqa: BLE001 - litellm 异常族统一转 LLMError
            status = getattr(exc, "status_code", None)
            body = str(exc)
            import sys as _sys
            logger.error("[llm:error] %s status=%s model=%r: %s", type(exc).__name__, status, self.model, body[:500], extra={"model": self.model})
            if status == 400:
                try:
                    _msgs = payload.get("messages", [])
                    _tools = payload.get("tools")
                    _diag = {
                        "keys": list(payload.keys()),
                        "n_messages": len(_msgs),
                        "n_tools": len(_tools) if _tools else 0,
                        "max_tokens": payload.get("max_tokens"),
                        "temperature": payload.get("temperature"),
                        "top_p": payload.get("top_p"),
                        "stream": payload.get("stream"),
                        "roles": [m.get("role") for m in _msgs[-8:]],
                        "empty_content_msgs": sum(1 for m in _msgs if not m.get("content") and not m.get("tool_calls")),
                        "tool_msg_empty": sum(1 for m in _msgs if m.get("role") == "tool" and not m.get("content")),
                    }
                    import sys as _sys2
                    logger.warning("[llm:400diag] %s", _diag)
                    _dump_400(payload, body)
                except Exception:
                    pass
            raise LLMError(f"LLM HTTP {status or '?'} (adapter model={self.model!r}): {body}") from exc

    def _build_payload(
        self,
        messages: List[Dict[str, Any]],
        kwargs: Dict[str, Any],
        *,
        stream: bool,
    ) -> Dict[str, Any]:
        """组装 litellm 出站 payload（chat / stream_chat 共用，仅 stream 位不同）。

        两处原本逐字段重复，任何一侧漏改都会让流式与非流式行为分叉
        （如漏带 stream_options 就拿不到 usage）。统一在此组装。
        """
        model = kwargs.get("model", self.model)
        payload: Dict[str, Any] = {
            "model": model,
            "messages": self.normalize_input(messages, model),
            "temperature": kwargs.get("temperature", self.temperature),
            "max_tokens": kwargs.get("max_tokens", self.max_tokens),
            "top_p": kwargs.get("top_p", self.top_p),
            "stream": stream,
        }
        if stream:
            payload["stream_options"] = {"include_usage": True}
        _eb = dict(self._extra_body or {})
        _kw_eb = kwargs.get("extra_body")
        if _kw_eb:
            _eb.update(_kw_eb)
        if _eb:
            payload["extra_body"] = _eb
        tools = kwargs.get("tools")
        if tools:
            payload["tools"] = tools
        return payload

    async def chat(self, messages: List[Dict[str, Any]], **kwargs: Any) -> LLMResult:
        payload = self._build_payload(messages, kwargs, stream=False)
        raw = await asyncio.to_thread(self._post, payload)
        return self.parse_output(raw)

    def _stream_post(
        self,
        payload: Dict[str, Any],
        on_token: Optional[Callable[[str], None]],
        on_reasoning: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """litellm 流式内核：SSE 解析/归一交 litellm，这里只做增量聚合。

        ``on_token`` 在子线程中被调用（调用方保证线程安全）；content delta 回调、
        reasoning_content 经 ``on_reasoning`` 逐段回调（实时思考通道，2026-09-06 新增）、
        tool_calls 增量只聚合不回调（工具调用不流式上抛）。
        """
        litellm = _resolve_litellm_mod()
        params: Dict[str, Any] = dict(
            model=self._litellm_model(payload.get("model")),
            messages=payload["messages"],
            temperature=payload.get("temperature"),
            max_tokens=payload.get("max_tokens"),
            top_p=payload.get("top_p"),
            api_base=self.base_url,
            api_key=self.api_key,
            timeout=self._request_timeout(),
            num_retries=0,
            stream=True,
            stream_options={"include_usage": True},
        )
        if payload.get("tools"):
            params["tools"] = payload["tools"]
        content_parts: List[str] = []
        reasoning_parts: List[str] = []
        tool_calls: List[Dict[str, Any]] = []
        usage: Optional[Dict[str, Any]] = None
        try:
            if payload.get("extra_body"):
                params["extra_body"] = payload["extra_body"]
            for chunk in self._completion_with_token_compat(litellm, params, stream=True):
                u = _objget(chunk, "usage")
                if u:
                    usage = u if isinstance(u, dict) else _resp_to_dict(u)
                choices = _objget(chunk, "choices") or []
                if not choices:
                    continue
                delta = _objget(choices[0], "delta") or {}
                c = _objget(delta, "content")
                if c:
                    content_parts.append(c)
                    if on_token:
                        on_token(c)
                r = _objget(delta, "reasoning_content")
                if r:
                    reasoning_parts.append(r)
                    if on_reasoning:
                        on_reasoning(r)
                for tc in _objget(delta, "tool_calls") or []:
                    idx = _objget(tc, "index", 0) or 0
                    while len(tool_calls) <= idx:
                        tool_calls.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                    tc_id = _objget(tc, "id")
                    if tc_id:
                        tool_calls[idx]["id"] = tc_id
                    fn = _objget(tc, "function") or {}
                    fn_name = _objget(fn, "name")
                    if fn_name:
                        tool_calls[idx]["function"]["name"] = fn_name
                    fn_args = _objget(fn, "arguments")
                    if fn_args:
                        tool_calls[idx]["function"]["arguments"] += fn_args
            return {
                "content": "".join(content_parts),
                "reasoning": "".join(reasoning_parts),
                "tool_calls": tool_calls,
                "usage": usage,
            }
        except Exception as exc:  # noqa: BLE001 - litellm 异常族统一转 LLMError
            status = getattr(exc, "status_code", None)
            body = str(exc)
            import sys as _sys
            logger.error("[llm:error:stream] %s status=%s model=%r: %s", type(exc).__name__, status, self.model, body[:500], extra={"model": self.model})
            if status == 400:
                try:
                    _msgs = payload.get("messages", [])
                    _tools = payload.get("tools")
                    _diag = {
                        "keys": list(payload.keys()),
                        "n_messages": len(_msgs),
                        "n_tools": len(_tools) if _tools else 0,
                        "max_tokens": payload.get("max_tokens"),
                        "temperature": payload.get("temperature"),
                        "roles": [m.get("role") for m in _msgs[-8:]],
                        "empty_content_msgs": sum(1 for m in _msgs if not m.get("content") and not m.get("tool_calls")),
                        "tool_msg_empty": sum(1 for m in _msgs if m.get("role") == "tool" and not m.get("content")),
                    }
                    import sys as _sys3
                    logger.warning("[llm:400diag:stream] %s", _diag)
                    _dump_400(payload, body)
                except Exception:
                    pass
            raise LLMError(f"LLM HTTP {status or '?'} (adapter model={self.model!r}): {body}") from exc

    async def stream_chat(
        self,
        messages: List[Dict[str, Any]],
        on_token: Optional[Callable[[str], None]] = None,
        on_reasoning: Optional[Callable[[str], None]] = None,
        **kwargs: Any,
    ) -> LLMResult:
        """流式生成。

        ⚠️ 线程契约（2026-09-11）：``on_token`` / ``on_reasoning`` 在
        ``asyncio.to_thread`` 的**工作线程**里逐 chunk 调用，不在事件循环线程。
        回调若触碰 asyncio 资源（SSE 发送、共享状态、UI 通知），调用方必须自行
        保证线程安全——典型做法是往 ``queue.Queue`` 投递、由事件循环侧
        ``loop.call_soon_threadsafe`` / 消费任务取出。直接跨线程操作共享可变状态
        会有竞态。回调应轻量、不抛异常（异常会中断流式聚合）。
        """
        payload = self._build_payload(messages, kwargs, stream=True)
        # 仅限制网络连接及相邻数据间隔，持续产出的长回答不按总耗时截断。
        agg = await asyncio.to_thread(self._stream_post, payload, on_token, on_reasoning)
        message: Dict[str, Any] = {"content": agg["content"]}
        if agg["tool_calls"]:
            message["tool_calls"] = agg["tool_calls"]
        if agg["reasoning"]:
            message["reasoning_content"] = agg["reasoning"]
        raw = {"choices": [{"message": message}], "model": payload["model"], "usage": agg["usage"]}
        return self.parse_output(raw)

    def parse_output(self, raw: Any) -> LLMResult:
        try:
            message = raw["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected LLM response: {raw!r:.300}") from exc
        tool_calls = list(message.get("tool_calls") or [])
        # 工具调用 id 兜底：部分模型/provider（如经 OpenRouter 路由的 GMICloud）在流式
        # tool_call delta 中不回 id，致 tool_calls[].id 为空串。空 id 经发送边界
        # repair_tool_pairs 会被误判配对并发往 provider，触发 400 "tool call id is invalid"。
        # 此处补确定性唯一 id，保证 assistant 与 tool 消息的 id 一致且合法。
        _ensure_tool_call_ids(tool_calls)
        reasoning = message.get("reasoning_content")
        if not reasoning:
            # litellm 部分 handler 把 reasoning 归档在 provider_specific_fields
            reasoning = (message.get("provider_specific_fields") or {}).get("reasoning_content")
        return LLMResult(
            content=message.get("content") or "",
            model=raw.get("model", self.model),
            usage=_normalize_usage(raw.get("usage")),
            raw=raw,
            tool_calls=tool_calls,
            reasoning=reasoning,
        )


class DeepSeekAdapter(OpenAICompatibleAdapter):
    """DeepSeek（OpenAI 兼容 /chat/completions）适配器 —— 零第三方依赖。"""

    def __init__(
        self,
        api_key: str,
        *,
        # 同上：不硬编码默认模型，由调用方从配置传入。
        model: Optional[str] = None,
        base_url: str = "https://api.deepseek.com/v1",
        **kwargs: Any,
    ) -> None:
        super().__init__(api_key, model=model, base_url=base_url, **kwargs)


class OpenAIAdapter(OpenAICompatibleAdapter):
    """OpenAI（GPT 系列）适配器 —— OpenAI 兼容协议。"""

    def __init__(
        self,
        api_key: str,
        *,
        # 与基类同律：默认模型不硬编码，由调用方从 models.json 显式传入。
        model: Optional[str] = None,
        base_url: str = "https://api.openai.com/v1",
        **kwargs: Any,
    ) -> None:
        super().__init__(api_key, model=model, base_url=base_url, **kwargs)


class GLMAdapter(OpenAICompatibleAdapter):
    """智谱 GLM 适配器 —— OpenAI 兼容端点（bigmodel paas v4）。"""

    def __init__(
        self,
        api_key: str,
        *,
        model: Optional[str] = None,
        base_url: str = "https://open.bigmodel.cn/api/paas/v4",
        **kwargs: Any,
    ) -> None:
        super().__init__(api_key, model=model, base_url=base_url, **kwargs)


class QwenAdapter(OpenAICompatibleAdapter):
    """阿里通义千问 Qwen 适配器 —— OpenAI 兼容端点（DashScope compatible-mode）。"""

    def __init__(
        self,
        api_key: str,
        *,
        model: Optional[str] = None,
        base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1",
        **kwargs: Any,
    ) -> None:
        super().__init__(api_key, model=model, base_url=base_url, **kwargs)

