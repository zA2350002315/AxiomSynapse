"""AxiomSynapse · LLM 调用抽象：BaseLLMAdapter / DeepSeekAdapter（litellm 内核）/ LLMRouter 多模型路由。
"""
from __future__ import annotations

# 默认采样温度 0.2（文档 §2.1：工具调用场景建议 0~0.3，提高 tool_calls 稳定性）。
# 需要 1.0 以上的创作场景由调用方显式覆盖。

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

# 推理模型思考+工具模式的发送边界兜底：工具调用轮 assistant 缺失 reasoning_content
# 时补此占位，避免 DeepSeek / Kimi / GLM 等返回 400（真实 reasoning 优先，此仅为罕见兜底）。
_REASONING_FALLBACK = "（思考过程已由引擎归档，此处为兼容回传占位）"

# 推理模型关键词启发式（**兜底用**，权威来源应是 models.json 的 ``reasoning`` 字段）。
# 仅当模型条目未显式声明 reasoning 时才生效——子串匹配必然有误判/漏判，
# 新增真实推理模型请在 models.json 里显式标注，别指望这里猜中。
_REASONING_MODEL_HINTS = (
    "deepseek", "kimi", "glm", "qwq", "reasoning", "think", "o1", "o3", "r1",
)


def _ensure_tool_call_ids(tool_calls: List[Dict[str, Any]]) -> None:
    """就地保证每条 tool_call 都有非空且合法唯一的 id。

    空/缺 id 来自模型流式未回 id（GMICloud 等严格 provider 会拒
    "tool call id is invalid"）。用 uuid 短串保证全局唯一且字母数字+下划线
    （所有 OpenAI 兼容 provider 接受），同时避免与模型真实 id 冲突。
    """
    import uuid as _uuid

    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        if not tc.get("id"):
            tc["id"] = f"call_{_uuid.uuid4().hex[:24]}"
def _dump_400(payload: Dict[str, Any], body: str) -> None:
    """诊断：400 时把精简后的请求体落到 .sa_400_debug.json（仅覆盖，便于复现定位）。

    **默认关闭**，需 ``SA_DEBUG_400=1`` 显式开启——无开关会让每次 400 都静默写盘，
    多实例还会互相覆盖（都落 cwd 同名文件），且"临时诊断"没有过期机制。

    ⚠️ 落盘内容含会话数据：完整消息序列的角色/工具调用摘要与报错原文。本地诊断
    可接受，但**不要**在共享环境或生产部署上开启，也不要把生成的文件贴进公开渠道。
    """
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


# ---------------------------------------------------------------------------
# 传输内核：litellm（业界标准归一化层，provider 怪癖由其兼容矩阵兜底）。
# 2026-08-28 起为唯一内核，自研 urllib 传输通道已移除（ClaudeAdapter 的
# Anthropic Messages API 通道不受影响）。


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
    # 必须在 import litellm 之前生效：litellm 首次 import 就去拉远程模型价目表，
    # 本机 CA 链验证 raw.githubusercontent.com 会失败（CERTIFICATE_VERIFY_FAILED），
    # 每次启动刷一条 WARNING。价目表仅用于费用估算，随包自带的本地备份足够，
    # 官方开关即 LITELLM_LOCAL_MODEL_COST_MAP=True（get_model_cost_map.py 头部注明）。
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm  # 延迟导入

    if not _LITELLM_READY:
        litellm.drop_params = True  # provider 不支持的参数自动丢弃（而非整请求 400）
        _LITELLM_READY = True
    return litellm


class LLMResult(BaseModel):
    """LLM 适配器的标准化输出（解耦具体模型 SDK 的响应结构）。

    ``tool_calls``：原生 function calling 的结构化调用列表（OpenAI 格式：
    ``[{"id", "type", "function": {"name", "arguments"}}]``），为空表示纯文本回复。
    """

    content: str
    model: str
    usage: Optional[Dict[str, Any]] = None
    raw: Optional[Any] = None
    tool_calls: List[Dict[str, Any]] = Field(default_factory=list)
    reasoning: Optional[str] = None  # 推理模型的 reasoning_content（独立思考通道）


def _normalize_usage(u: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """归一化各厂商 usage 为统一字段，便于命中率遥测统一处理。

    厂商原始字段差异：
    - OpenAI    : prompt_tokens/completion_tokens/total_tokens
                  + prompt_tokens_details.cached_tokens
    - DeepSeek  : prompt_tokens/... + prompt_cache_hit_tokens / prompt_cache_miss_tokens
    - Anthropic : input_tokens/output_tokens
                  + cache_read_input_tokens / cache_creation_input_tokens

    归一化后统一提供（保留厂商原始字段不删除，OTLP export 仍可用）：
    - prompt_tokens / completion_tokens / total_tokens（Anthropic 的 input/output 映射过来）
    - prompt_cache_hit_tokens（命中缓存的输入 token；前端 cachedOf / tracer._accrue_tokens 读取）
    - cache_read_input_tokens / cache_creation_input_tokens（Anthropic 原生，别名对齐）
    - cache_read_tokens / cache_creation_tokens（统一别名）+ cache_hit_rate
    """
    if not isinstance(u, dict):
        return u
    out: Dict[str, Any] = dict(u)
    prompt = int(out.get("prompt_tokens") or out.get("input_tokens") or 0)
    completion = int(out.get("completion_tokens") or out.get("output_tokens") or 0)
    total = int(out.get("total_tokens") or (prompt + completion) or 0)
    # 逐字段显式判 None（2026-09-11）：此前用 ``or`` 链，cached_tokens=0（合法的
    # "命中 0 token"）会穿透到下一个厂商字段，多厂商字段并存时取到错误来源。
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
    """LLM 调用抽象基类。

    子类只需实现 ``chat``（内部自由使用任意 SDK）；框架统一通过
    ``normalize_input`` / ``parse_output`` 规约消息与输出格式。
    """

    model: str = "unknown"

    # 是否要求回传 reasoning_content（推理模型）。
    # 由配置层（models.json 的 ``reasoning`` 字段）在构造适配器时显式注入；
    # 为 None 表示配置未声明，回退到下面的关键词启发式。
    # 核心层不反向依赖 app / models.json，故只提供接收槽位、不自行读配置。
    _reasoning: Optional[bool] = None
    # 是否把所有 system 消息合并到开头唯一一条（严格模板如 Qwen3.x 只允许开头
    # 恰好一条 system）。默认关闭，云端宽松 provider 保持原顺序；仅本地适配器开启。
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
        """规范化输入：过滤非法字段，确保 role/content 合法，并清洗 function-calling 配对。

        发送边界的最终防线（在 ``session_io.sanitize_messages`` 之后再次把关），
        处理 GMICloud / MiniMax 等严格 provider 对 tool-calling 协议的校验：
        - ``role=tool`` 消息必须带合法 ``tool_call_id`` 且能匹配某条 assistant tool_calls；
        - assistant ``tool_calls`` 必须 id 非空、``function.name`` 非空，arguments 空串补 ``"{}"``；
        - 畸形/孤儿消息直接丢弃，避免触发 400 invalid_request_error。

        推理模型（DeepSeek / Kimi / GLM 等）工具调用轮必须回传 ``reasoning_content``，
        否则 API 400；非推理模型（MiniMax 等）不强制，仅原样回传已有值。
        """
        if model is None:
            model = self.model
        base: List[Dict[str, Any]] = []
        prev_role = ""
        # 2026-09-22 性能优化：_is_reasoning_model 提到循环外，每个节点只调用一次
        # （函数内部已按 model name 缓存，避免 50 条历史 = 50 次重复调用+重复 WARNING）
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
                    # 模型当轮产出的真实 reasoning 原样回传（OpenRouter 亦要求
                    # 保留 reasoning_details 以延续思考上下文）
                    entry["reasoning_content"] = msg["reasoning_content"]
                elif _rm and prev_role == "tool":
                    # 工具轮之后的 assistant 回答：thinking 模式同样要求回传
                    # reasoning_content（实测 DeepSeek 缺省也 400），补占位兜底。
                    entry["reasoning_content"] = _REASONING_FALLBACK
            base.append(entry)
            prev_role = role

        # —— 配对清洗：剔除孤儿 tool 消息 / 畸形 tool_calls（严格 provider 会 400）——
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
        """判断该模型是否要求回传 ``reasoning_content``（推理模型）。

        判定优先级：
        1. **配置显式声明**（``self._reasoning``）——来自 models.json 条目的
           ``reasoning`` 字段，是唯一可靠的真相源；
        2. **关键词启发式**——仅当配置未声明时的兜底。子串匹配本质很脆
           （误判会给非推理模型塞占位字段、漏判则 DeepSeek 类直接 400），
           所以新增模型**务必**在 models.json 里显式标 ``reasoning``，
           不要依赖这里的猜测。

        2026-09-22 性能优化：按 model name 缓存结果（类级 dict），避免每条消息
        重复调用+重复打 WARNING。启发式猜测的 WARNING 每个模型只打一次。
        """
        if self._reasoning is not None:
            return bool(self._reasoning)
        m = (model or self.model or "").lower()
        # 类级缓存：按 model name 缓存启发式猜测结果
        _cache = getattr(BaseLLMAdapter, "_reasoning_model_cache", None)
        if _cache is None:
            _cache = {}
            BaseLLMAdapter._reasoning_model_cache = _cache
        if m in _cache:
            return _cache[m]
        result = any(k in m for k in _REASONING_MODEL_HINTS)
        _cache[m] = result
        # 兜底猜测时打警告（每个模型只打一次，由缓存保证），提醒应该显式声明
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
        litellm = _litellm_mod()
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
        litellm = _litellm_mod()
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
