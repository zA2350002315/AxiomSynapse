"""结构化输出校验 + 轻量依赖注入（对标 Pydantic AI）—— 把模型输出漂移变成可捕获异常。

- ``StructuredOutputError``：LLM 输出漂移（JSON 非法 / schema 不符）→ 携带原始文本的异常，
  调用方可以重试、降级或记录，而不是静默吞掉坏数据。
- ``validate_json(text, model)``：从含噪文本提取 JSON 并按 Pydantic model 校验。
- ``extract_json(text)``：健壮提取首个 JSON 对象（兼容 ```json 代码块 / 前后废话）。
- ``ToolContext`` / ``with_context``：会话级依赖注入——工具函数声明 ``ctx`` 形参，
  注册时由包装器闭包注入（不动 ToolRegistry 框架核心）。
"""
from __future__ import annotations

import functools
import inspect
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

M = TypeVar("M", bound=BaseModel)

# 兼容 ```json ... ``` 围栏的 JSON 提取
_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", re.S)
_OBJ_RE = re.compile(r"\{.*\}", re.S)
_ARR_RE = re.compile(r"\[.*\]", re.S)


class StructuredOutputError(ValueError):
    """LLM 输出不满足结构化要求（JSON 非法或 schema 漂移）。"""

    def __init__(self, message: str, *, raw: str = ""):
        super().__init__(message)
        self.raw = raw  # 原始文本（供重试提示/诊断）


def extract_json(text: str) -> str:
    """从 LLM 输出中提取首个 JSON（对象优先；支持 fenced code block）。"""
    if not text:
        raise StructuredOutputError("空输出，无法提取 JSON", raw=text)
    m = _FENCE_RE.search(text)
    if m:
        return m.group(1).strip()
    m = _OBJ_RE.search(text)
    if m:
        return m.group(0).strip()
    m = _ARR_RE.search(text)
    if m:
        return m.group(0).strip()
    raise StructuredOutputError("输出中未找到 JSON 对象", raw=text)


def validate_json(text: str, model: Type[M]) -> M:
    """提取 JSON 并按 Pydantic model 校验；非法/漂移抛 StructuredOutputError（带原文）。"""
    raw = extract_json(text)
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        errs = "; ".join(f"{e['loc']}: {e['msg']}" for e in exc.errors()[:5])
        raise StructuredOutputError(f"JSON 合法但 schema 不符：{errs}", raw=text) from exc
    except json.JSONDecodeError as exc:
        raise StructuredOutputError(f"JSON 解析失败：{exc}", raw=text) from exc


# ============================================================================
# 轻量依赖注入（RunContext 式）：工具函数声明 ctx 形参，注册时闭包注入
# ============================================================================
@dataclass
class ToolContext:
    """工具可注入的会话级上下文（agent 引用 / thread / 模型 / 环境 / 启动时间）。"""

    thread_id: str = ""
    model: str = ""
    agent: Any = None          # 宿主 ToolAgent（经它访问 memory/tracer/router）
    env: Dict[str, str] = field(default_factory=dict)
    started_at: float = 0.0


def with_context(fn: Callable, ctx: ToolContext) -> Callable:
    """包装工具函数：把 ``ctx`` 形参从闭包注入，注册后模型只传业务参数。

    用法::

        def my_tool(ctx: ToolContext, query: str) -> str:
            return f"thread={ctx.thread_id} query={query}"

        registry.register(with_context(my_tool, ctx))

    与 ToolRegistry 兼容：显式设置 ``__signature__``（剔除 ctx 形参），
    pydantic 参数模型只含业务参数。
    """
    params = inspect.signature(fn).parameters
    has_ctx = "ctx" in params
    sig = None
    if has_ctx:
        sig = inspect.Signature(
            parameters=[p for n, p in params.items() if n != "ctx"],
            return_annotation=inspect.Signature.empty,
        )

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def _wrapped(*args: Any, **kwargs: Any) -> Any:
            if has_ctx and "ctx" not in kwargs:
                kwargs["ctx"] = ctx
            return await fn(*args, **kwargs)
    else:
        @functools.wraps(fn)
        def _wrapped(*args: Any, **kwargs: Any) -> Any:
            if has_ctx and "ctx" not in kwargs:
                kwargs["ctx"] = ctx
            return fn(*args, **kwargs)

    if sig is not None:
        _wrapped.__signature__ = sig  # type: ignore[attr-defined]
    return _wrapped
