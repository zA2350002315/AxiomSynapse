"""AxiomSynapse · LLM 适配基础层：LLMResult / BaseLLMAdapter / 公共归一化工具。"""
from __future__ import annotations

import asyncio
import os
import json
import itertools
import logging
import re
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from functools import wraps
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
    Sequence,
    Type,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from pydantic import BaseModel, Field, ValidationError, create_model

from .core import LLMError, NonRetryableError

logger = logging.getLogger(__name__)

def _requires_completion_tokens(message: str) -> bool:
    text = message.lower()
    return (bool(re.search(r"(?<![a-z_])max_tokens(?![a-z_])", text))
            and "max_completion_tokens" in text
            and ("not supported" in text or "unsupported" in text))

_REASONING_FALLBACK = "（思考过程已由引擎归档，此处为兼容回传占位）"

_REASONING_MODEL_HINTS = (
    "deepseek", "kimi", "glm", "qwq", "reasoning", "think", "o1", "o3", "r1",
)

def _ensure_tool_call_ids(tool_calls: List[Dict[str, Any]]) -> None:
    """就地保证每条 tool_call 都有非空且合法唯一的 id。"""
    import uuid as _uuid

    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        if not tc.get("id"):
            tc["id"] = f"call_{_uuid.uuid4().hex[:24]}"
def _dump_400(payload: Dict[str, Any], body: str) -> None:
    """诊断：400 时把精简后的请求体落到 .sa_400_debug.json（仅覆盖，便于复现定位）。"""
    if os.environ.get("SA_DEBUG_400", "0") != "1":
        return
    try:
        msgs = []
        for m in payload.get("messages", []):
            e: Dict[str, Any] = {"role": m.get("role")}
            if m.get("role") == "assistant" and m.get("tool_calls"):
                e["tool_calls"] = [
                    {
                        "id": tc.get("id"),
                        "name": (tc.get("function") or {}).get("name"),
                        "args": (tc.get("function") or {}).get("arguments") or "",
                    }
                    for tc in m["tool_calls"]
                ]
            if m.get("role") == "tool":
                e["tool_call_id"] = m.get("tool_call_id")
            if "reasoning_content" in m:
                e["reasoning"] = True
            msgs.append(e)
        summary = {
            "model": payload.get("model"),
            "temperature": payload.get("temperature"),
            "max_tokens": payload.get("max_tokens"),
            "n_tools": len(payload.get("tools", []) or []),
            "messages": msgs,
            "raw_error": body[:1200],
        }
        with open(".sa_400_debug.json", "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

def _objget(obj: Any, key: str, default: Any = None) -> Any:
    """dict / 对象两读：litellm 流式 chunk 的 delta/tool_call 可能是 pydantic 对象。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)

def _resp_to_dict(resp: Any) -> Dict[str, Any]:
    """litellm ModelResponse → 纯 dict（parse_output 契约）。"""
    try:
        return resp.model_dump()  # pydantic v2
    except Exception:
        pass
    try:
        return json.loads(resp.json())
    except Exception:
        return dict(resp)

_LITELLM_READY = False

def _litellm_mod():
    """惰性加载 litellm（较重，仅 litellm 后端需要）；全局配置一次。"""
    global _LITELLM_READY
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm  # 延迟导入

    if not _LITELLM_READY:
        litellm.drop_params = True  # provider 不支持的参数自动丢弃（而非整请求 400）
        _LITELLM_READY = True
    return litellm

class LLMResult(BaseModel):
    """LLM 适配器的标准化输出（解耦具体模型 SDK 的响应结构）。"""

    content: str
    model: str
    usage: Optional[Dict[str, Any]] = None
    raw: Optional[Any] = None
    tool_calls: List[Dict[str, Any]] = Field(default_factory=list)
    reasoning: Optional[str] = None  # 推理模型的 reasoning_content（独立思考通道）

def _normalize_usage(u: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """归一化各厂商 usage 为统一字段，便于命中率遥测统一处理。"""
    if not isinstance(u, dict):
        return u
    out: Dict[str, Any] = dict(u)
    prompt = int(out.get("prompt_tokens") or out.get("input_tokens") or 0)
    completion = int(out.get("completion_tokens") or out.get("output_tokens") or 0)
    total = int(out.get("total_tokens") or (prompt + completion) or 0)
    def _first_present(*vals: Any) -> int:
        for v in vals:
            if v is not None:
                try:
                    return int(v)
                except (TypeError, ValueError):
                    continue
        return 0

    cache_read = _first_present(
        (out.get("prompt_tokens_details") or {}).get("cached_tokens"),
        out.get("prompt_cache_hit_tokens"),
        out.get("cache_read_input_tokens"),
    )
    cache_creation = _first_present(out.get("cache_creation_input_tokens"))
    hit_rate = (int(cache_read or 0) / prompt) if prompt else 0.0
    out["prompt_tokens"] = prompt
    out["completion_tokens"] = completion
    out["total_tokens"] = total
    out["prompt_cache_hit_tokens"] = int(cache_read or 0)
    out["cache_read_input_tokens"] = int(cache_read or 0)
    out["cache_creation_input_tokens"] = int(cache_creation or 0)
    out["cache_read_tokens"] = int(cache_read or 0)
    out["cache_creation_tokens"] = int(cache_creation or 0)
    out["cache_hit_rate"] = round(hit_rate, 4)
    return out

class BaseLLMAdapter(ABC):
    """LLM 调用抽象基类。"""

    model: str = "unknown"

    _reasoning: Optional[bool] = None
    _merge_system_to_head: bool = False

    @abstractmethod
    async def chat(self, messages: List[Dict[str, Any]], **kwargs: Any) -> LLMResult:
        """调用模型。messages 为 [{role, content}, ...] 规范格式，返回 LLMResult。"""

    async def stream_chat(
        self,
        messages: List[Dict[str, Any]],
        on_token: Optional[Callable[[str], None]] = None,
        **kwargs: Any,
    ) -> LLMResult:
        """流式调用模型。增量 token 经 ``on_token`` 同步回调上抛（在子线程中执行，
        回调必须轻量、线程安全）；默认降级为一次性回调完整内容，子类可覆盖为真流式。"""
        result = await self.chat(messages, **kwargs)
        if on_token and result.content:
            on_token(result.content)
        return result

    def normalize_input(
        self, messages: List[Dict[str, Any]], model: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """规范化输入：过滤非法字段，确保 role/content 合法，并清洗 function-calling 配对。"""
        if model is None:
            model = self.model
        base: List[Dict[str, Any]] = []
        prev_role = ""
        _rm = self._is_reasoning_model(model)
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if isinstance(content, (dict, list)):
                content = json.dumps(content, ensure_ascii=False)
            elif content is None:
                content = ""
            entry: Dict[str, Any] = {"role": str(role), "content": str(content)}
            if role == "tool" and msg.get("tool_call_id"):
                entry["tool_call_id"] = str(msg["tool_call_id"])
            if role == "assistant":
                tcs = msg.get("tool_calls")
                if tcs:
                    entry["tool_calls"] = tcs
                    if _rm:
                        entry["reasoning_content"] = (
                            msg.get("reasoning_content") or _REASONING_FALLBACK
                        )
                    elif msg.get("reasoning_content"):
                        entry["reasoning_content"] = msg["reasoning_content"]
                elif msg.get("reasoning_content"):
                    entry["reasoning_content"] = msg["reasoning_content"]
                elif _rm and prev_role == "tool":
                    entry["reasoning_content"] = _REASONING_FALLBACK
            base.append(entry)
            prev_role = role

        valid_ids: set = set()
        for m in base:
            for tc in (m.get("tool_calls") or []):
                fn = tc.get("function") or {}
                if tc.get("id") and fn.get("name"):
                    valid_ids.add(tc["id"])
        cleaned: List[Dict[str, Any]] = []
        for m in base:
            if m.get("role") == "tool":
                if m.get("tool_call_id") in valid_ids:
                    cleaned.append(m)
                continue
            if m.get("role") == "assistant" and m.get("tool_calls"):
                good = []
                for tc in m["tool_calls"]:
                    fn = tc.get("function") or {}
                    if tc.get("id") and fn.get("name"):
                        if not fn.get("arguments"):
                            fn["arguments"] = "{}"
                        good.append(tc)
                if good:
                    nm = dict(m)
                    nm["tool_calls"] = good
                    cleaned.append(nm)
                else:
                    nm = dict(m)
                    nm.pop("tool_calls", None)
                    if not nm.get("content"):
                        nm["content"] = ""
                    cleaned.append(nm)
            else:
                cleaned.append(m)
        if self._merge_system_to_head:
            sys_msgs = [m for m in cleaned if m.get("role") == "system"]
            rest = [m for m in cleaned if m.get("role") != "system"]
            if sys_msgs:
                head = dict(sys_msgs[0])
                head["content"] = "\n\n".join(m.get("content", "") for m in sys_msgs)
                head.pop("tool_calls", None)
                head.pop("tool_call_id", None)
                cleaned = [head] + rest
        return cleaned

    def _is_reasoning_model(self, model: Optional[str] = None) -> bool:
        """判断该模型是否要求回传 ``reasoning_content``（推理模型）。"""
        if self._reasoning is not None:
            return bool(self._reasoning)
        m = (model or self.model or "").lower()
        _cache = getattr(BaseLLMAdapter, "_reasoning_model_cache", None)
        if _cache is None:
            _cache = {}
            BaseLLMAdapter._reasoning_model_cache = _cache
        if m in _cache:
            return _cache[m]
        result = any(k in m for k in _REASONING_MODEL_HINTS)
        _cache[m] = result
        import logging
        logging.getLogger(__name__).warning(
            "模型 %s 未在 models.json 显式声明 reasoning，用子串猜测=%s。"
            "请在 models.json 里加 reasoning: true/false", m, result
        )
        return result

    def parse_output(self, raw: Any) -> LLMResult:
        """解析供应商原始响应为 LLMResult（子类可覆写）。"""
        if isinstance(raw, str):
            return LLMResult(content=raw, model=self.model)
        raise LLMError(f"Unexpected LLM raw output: {type(raw).__name__}")

def _resolve_litellm_mod():
    """通过门面模块解析 _litellm_mod，确保测试中 patch("synapse_agent.llm._litellm_mod") 生效。"""
    import sys
    facade = sys.modules.get("synapse_agent.llm")
    fn = getattr(facade, "_litellm_mod", None) if facade is not None else None
    return fn() if callable(fn) else _litellm_mod()
