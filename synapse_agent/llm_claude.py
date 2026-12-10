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
    """Anthropic Claude（Messages API）适配器 —— 标准库 urllib 实现，零第三方依赖。

    将 Anthropic 协议与框架内部 OpenAI 格式规范互转：
    - 请求：``role=system`` 消息抽为顶层 ``system``；``tool_calls`` 转 ``tool_use`` 内容块；
      ``role=tool`` 转 ``tool_result`` 内容块。
    - 响应：``content`` 块中的 ``text`` / ``tool_use`` 聚合成 LLMResult（tool_calls 统一为
      OpenAI 格式 ``{"id","type":"function","function":{"name","arguments"}}``）。
    """

    def __init__(
        self,
        api_key: str,
        *,
        # 与基类同律：默认模型不硬编码，由调用方从 models.json 显式传入。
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

    # ---------- 协议互转 ----------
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
        # 空内容且无工具调用的 assistant 不携带任何信息——它是 normalize_input 剥掉
        # 全畸形 tool_calls 后的退化产物（正文也为空）。Anthropic 拒收空文本块，
        # 补占位反而污染上下文，直接剔除。必须在合并前剔除，否则会把两条 user
        # 挤成相邻（合并随后会处理，但顺序上先剔更干净）。
        conv = [
            mm for mm in conv
            if not (mm["role"] == "assistant" and not mm.get("content"))
        ]

        # Anthropic 要求 role 严格交替：**所有**相邻同 role 都要合并（原实现只合 user）。
        # 相邻 assistant 是可达的：上面剔除空 assistant 后，前一条 assistant 可能与
        # 后一条 assistant 直接相邻（外部注入 / 历史恢复的空 id 消息即可触发，
        # 引擎自产消息已被 _ensure_tool_call_ids 兜底）。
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
        # temperature 透传：此前本适配器完全忽略该参数，Anthropic 侧默认 1.0 会
        # 盖掉全局配置的低温（如 0.2），导致 Claude 与 OpenAI 系适配器的输出随机性
        # 不一致。未指定则不写入字段，仍沿用服务端默认。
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
        # 流式 tool 调用不得丢弃（2026-09-02 修复）：_stream_post 已把 tool_use 增量聚合成
        # agg["tool_calls"]，组装 raw 时必须还原为 Anthropic tool_use 内容块——否则
        # parse_output 解析不出 tool_calls，Claude 流式工具轮整轮丢失（回复为空/错失工具调用）。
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

