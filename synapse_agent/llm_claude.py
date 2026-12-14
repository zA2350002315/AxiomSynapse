"""AxiomSynapse · Anthropic Claude Messages API 适配器。"""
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
    _ensure_tool_call_ids,
    _normalize_usage,
    _objget,
    _resolve_litellm_mod,
    _resp_to_dict,
)

logger = logging.getLogger(__name__)

class ClaudeAdapter(BaseLLMAdapter):
    """Anthropic Claude（Messages API）适配器 —— 标准库 urllib 实现，零第三方依赖。"""

    def __init__(
        self,
        api_key: str,
        *,
        model: Optional[str] = None,
        base_url: str = "https://api.anthropic.com",
        timeout: float = float(os.environ.get("SA_LLM_TIMEOUT", "180")),
        temperature: float = 0.2,
        max_tokens: int = int(os.environ.get("SA_MAX_TOKENS", "128000")),
        anthropic_version: str = "2023-06-01",
        reasoning: Optional[bool] = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.anthropic_version = anthropic_version
        self._reasoning = reasoning

    def _to_anthropic(self, messages: List[Dict[str, Any]]):
        """返回 (system_text, anthropic_messages)。"""
        system_parts: List[str] = []
        conv: List[Dict[str, Any]] = []
        for m in self.normalize_input(messages):
            role = m["role"]
            content = m["content"]
            if role == "system":
                system_parts.append(content)
                continue
            if role == "assistant":
                blocks: List[Dict[str, Any]] = []
                if content:
                    blocks.append({"type": "text", "text": content})
                for tc in m.get("tool_calls") or []:
                    fn = tc.get("function", {}) or {}
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except (json.JSONDecodeError, TypeError):
                        args = {}
                    blocks.append({
                        "type": "tool_use",
                        "id": tc.get("id") or "",
                        "name": fn.get("name") or "",
                        "input": args,
                    })
                conv.append({"role": "assistant", "content": blocks})
            elif role == "tool":
                conv.append({
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": m.get("tool_call_id") or "",
                        "content": content,
                    }],
                })
            else:  # user
                conv.append({"role": "user", "content": content})
        conv = [
            mm for mm in conv
            if not (mm["role"] == "assistant" and not mm.get("content"))
        ]

        def _as_blocks(c: Any) -> List[Dict[str, Any]]:
            """content 归一为内容块列表（user 可能是裸字符串，assistant 已是块列表）。"""
            if isinstance(c, list):
                return c
            if c:
                return [{"type": "text", "text": c}]
            return []

        merged: List[Dict[str, Any]] = []
        for mm in conv:
            if merged and merged[-1]["role"] == mm["role"]:
                prev = merged[-1]["content"]
                if not isinstance(prev, list):
                    prev = _as_blocks(prev)
                    merged[-1]["content"] = prev
                prev.extend(_as_blocks(mm["content"]))
            else:
                merged.append(mm)
        system = "\n\n".join(system_parts) if system_parts else None
        return system, merged

    @staticmethod
    def _convert_tools(tools: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for t in tools or []:
            fn = t.get("function", t) if isinstance(t, dict) else {}
            out.append({
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "input_schema": fn.get("parameters", {}) or {},
            })
        return out

    def _headers(self) -> Dict[str, str]:
        return {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": self.anthropic_version,
        }

    def _post(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        url = f"{self.base_url}/v1/messages"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=self._headers(),
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            retry = exc.headers.get("Retry-After") if exc.headers else None
            suffix = f" (Retry-After: {retry})" if retry else ""
            raise LLMError(f"Claude HTTP {exc.code}{suffix}: {body}") from exc
        except urllib.error.URLError as exc:
            raise LLMError(f"Claude network error: {exc.reason}") from exc

    async def chat(self, messages: List[Dict[str, Any]], **kwargs: Any) -> LLMResult:
        system, conv = self._to_anthropic(messages)
        payload: Dict[str, Any] = {
            "model": kwargs.get("model", self.model),
            "max_tokens": kwargs.get("max_tokens", self.max_tokens),
            "messages": conv,
            "stream": False,
        }
        _temp = kwargs.get("temperature", getattr(self, "temperature", None))
        if _temp is not None:
            payload["temperature"] = float(_temp)
        if system:
            payload["system"] = system
        tools = kwargs.get("tools")
        if tools:
            payload["tools"] = self._convert_tools(tools)
        raw = await asyncio.to_thread(self._post, payload)
        return self.parse_output(raw)

    def parse_output(self, raw: Any) -> LLMResult:
        try:
            blocks = raw["content"]
            model = raw.get("model", self.model)
            usage = raw.get("usage")
        except (KeyError, TypeError) as exc:
            raise LLMError(f"Unexpected Claude response: {raw!r:.300}") from exc
        content_parts: List[str] = []
        reasoning_parts: List[str] = []
        tool_calls: List[Dict[str, Any]] = []
        for blk in blocks:
            btype = blk.get("type")
            if btype == "text":
                content_parts.append(blk.get("text", ""))
            elif btype == "thinking":
                reasoning_parts.append(blk.get("thinking", ""))
            elif btype == "tool_use":
                tool_calls.append({
                    "id": blk.get("id", ""),
                    "type": "function",
                    "function": {
                        "name": blk.get("name", ""),
                        "arguments": json.dumps(blk.get("input", {}), ensure_ascii=False),
                    },
                })
        return LLMResult(
            content="".join(content_parts),
            model=model,
            usage=_normalize_usage(usage),
            raw=raw,
            tool_calls=tool_calls,
            reasoning="".join(reasoning_parts) or None,
        )

    def _stream_post(
        self,
        payload: Dict[str, Any],
        on_token: Optional[Callable[[str], None]],
        on_reasoning: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """同步流式 POST：逐行解析 Anthropic SSE 事件（data: JSON），聚合完整响应。"""
        url = f"{self.base_url}/v1/messages"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=self._headers(),
        )
        content_parts: List[str] = []
        reasoning_parts: List[str] = []
        tool_calls: List[Dict[str, Any]] = []
        usage: Optional[Dict[str, Any]] = None
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    try:
                        evt = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    etype = evt.get("type")
                    if etype == "message_start":
                        usage = (evt.get("message") or {}).get("usage")
                    elif etype == "content_block_delta":
                        delta = evt.get("delta") or {}
                        dt = delta.get("type")
                        if dt == "text_delta":
                            t = delta.get("text", "")
                            content_parts.append(t)
                            if on_token:
                                on_token(t)
                        elif dt == "thinking_delta":
                            _th = delta.get("thinking", "")
                            reasoning_parts.append(_th)
                            if on_reasoning:
                                on_reasoning(_th)
                        elif dt == "input_json_delta":
                            partial = delta.get("partial_json", "")
                            if tool_calls:
                                tool_calls[-1]["function"]["arguments"] += partial
                    elif etype == "content_block_start":
                        blk = evt.get("content_block") or {}
                        if blk.get("type") == "tool_use":
                            tool_calls.append({
                                "id": blk.get("id", ""),
                                "type": "function",
                                "function": {"name": blk.get("name", ""), "arguments": ""},
                            })
                    elif etype == "message_delta":
                        u = evt.get("usage") or {}
                        if u:
                            usage = {**(usage or {}), **u}
                    elif etype == "message_stop":
                        break
            return {
                "content": "".join(content_parts),
                "reasoning": "".join(reasoning_parts),
                "tool_calls": tool_calls,
                "usage": usage,
            }
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            retry = exc.headers.get("Retry-After") if exc.headers else None
            suffix = f" (Retry-After: {retry})" if retry else ""
            raise LLMError(f"Claude HTTP {exc.code}{suffix}: {body}") from exc
        except urllib.error.URLError as exc:
            raise LLMError(f"Claude network error: {exc.reason}") from exc

    async def stream_chat(
        self,
        messages: List[Dict[str, Any]],
        on_token: Optional[Callable[[str], None]] = None,
        on_reasoning: Optional[Callable[[str], None]] = None,
        **kwargs: Any,
    ) -> LLMResult:
        system, conv = self._to_anthropic(messages)
        payload: Dict[str, Any] = {
            "model": kwargs.get("model", self.model),
            "max_tokens": kwargs.get("max_tokens", self.max_tokens),
            "messages": conv,
            "stream": True,
        }
        if system:
            payload["system"] = system
        tools = kwargs.get("tools")
        if tools:
            payload["tools"] = self._convert_tools(tools)
        agg = await asyncio.to_thread(self._stream_post, payload, on_token, on_reasoning)
        content_blocks: List[Dict[str, Any]] = []
        if agg["content"]:
            content_blocks.append({"type": "text", "text": agg["content"]})
        for _tc in agg["tool_calls"]:
            _fn = _tc.get("function") or {}
            try:
                _args = json.loads(_fn.get("arguments") or "{}")
            except (json.JSONDecodeError, TypeError):
                _args = {}
            content_blocks.append({
                "type": "tool_use",
                "id": _tc.get("id") or "",
                "name": _fn.get("name") or "",
                "input": _args,
            })
        raw = {
            "content": content_blocks,
            "model": payload["model"],
            "usage": agg["usage"],
        }
        return self.parse_output(raw)

