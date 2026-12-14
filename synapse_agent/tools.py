"""AxiomSynapse · 工具与接口抽象层：ToolRegistry 注册 + JSON Schema 提取 + 异步 safe_call。
"""
from __future__ import annotations

import asyncio
import os
import inspect
import json
import logging
import re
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

from .core import SynapseError


@dataclass
class ToolSpec:
    """注册后的工具描述：name / description / 参数 JSON Schema / 原函数 / 来源 / 优先级。"""

    name: str
    description: str
    parameters: Dict[str, Any]
    func: Callable
    source: Optional[str] = None  # 工具来源（如 MCP server 名）；None = 本地注册
    priority: int = 0  # 工具优先级，数字越大越排在 tools 列表前面，模型更可能选择
    read_only: Optional[bool] = None
    source_version: Optional[str] = None


@dataclass
class ToolResult:
    """safe_call 的标准化结果（永不抛异常，错误写入 error 字段）。"""

    ok: bool
    name: str
    result: Any = None
    error: Optional[str] = None


@dataclass
class ToolCall:
    """解析 LLM 输出的工具调用意图。"""

    ok: bool
    name: Optional[str]
    args: Dict[str, Any]
    error: Optional[str] = None


def _type_to_schema(t: Any) -> Dict[str, Any]:
    """将 Python 类型注解映射为 JSON Schema 片段。"""
    if t is Any or t is inspect.Parameter.empty:
        return {}
    origin = get_origin(t)
    args = get_args(t)
    if origin is Union:
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1:
            schema = _type_to_schema(non_none[0])
            schema["nullable"] = True
            return schema
        return {"anyOf": [_type_to_schema(a) for a in args]}
    if isinstance(t, type) and issubclass(t, Enum):
        return {"type": "string", "enum": [m.value for m in t]}
    if t is str:
        return {"type": "string"}
    if t is int:
        return {"type": "integer"}
    if t is float:
        return {"type": "number"}
    if t is bool:
        return {"type": "boolean"}
    if t is list or origin is list:
        items = _type_to_schema(args[0]) if args else {}
        return {"type": "array", "items": items}
    if t is dict or origin is dict:
        return {"type": "object"}
    if isinstance(t, type) and issubclass(t, BaseModel):
        return t.model_json_schema()
    return {}


def _parse_docstring(doc: Optional[str]) -> tuple[str, Dict[str, str]]:
    """解析 Google 风格 Docstring：返回 (概述, {参数名: 描述})。"""
    if not doc:
        return "", {}
    lines = doc.strip().splitlines()
    summary = lines[0].strip() if lines else ""
    args_desc: Dict[str, str] = {}
    in_args = False
    for line in lines[1:]:
        stripped = line.strip()
        lower = stripped.lower()
        if lower.startswith("args:") or lower.startswith("参数"):
            in_args = True
            continue
        if in_args:
            if lower.startswith(("returns", "return", "返回", "example", "示例", "raises")):
                break
            m = re.match(r"^([A-Za-z_]\w*)\s*(?:\([^)]*\))?\s*[:：]\s*(.+)$", stripped)
            if m:
                args_desc[m.group(1)] = m.group(2).strip()
    return summary, args_desc


def _build_parameters_schema(fn: Callable, args_desc: Dict[str, str]) -> Dict[str, Any]:
    """由函数签名 + 类型注解 + Docstring 组装标准 JSON Schema。"""
    hints = get_type_hints(fn)
    sig = inspect.signature(fn)
    properties: Dict[str, Any] = {}
    required: List[str] = []
    for pname, param in sig.parameters.items():
        if pname in ("self", "cls"):
            continue
        prop = _type_to_schema(hints.get(pname, Any))
        if pname in args_desc:
            prop["description"] = args_desc[pname]
        if param.default is inspect.Parameter.empty:
            required.append(pname)
        elif param.default is not None:
            prop["default"] = param.default
        properties[pname] = prop
    return {"type": "object", "properties": properties, "required": required}


class _ToolError(str):
    """Preserve failure provenance without changing the JSON text returned to callers."""


def parse_tool_error(value: Any) -> Optional[dict]:
    """Only the explicit error contract changes a successful transport into a tool failure."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return None
    if (isinstance(value, dict) and isinstance(value.get("error_code"), str)
            and value["error_code"].strip() and isinstance(value.get("message"), str)
            and type(value.get("retryable")) is bool):
        return value
    return None


def tool_error(error_code: str, message: str, retryable: bool = False, **extra: Any) -> str:
    """统一错误契约（文档 §3.2.4）：{error_code, message, retryable, ...}。

    模型据此决策：retryable=true → 修正参数/重试一次；false → 换工具或如实告知。
    所有工具错误的唯一出口格式——禁止裸字符串前缀（[错误]/[拦截]）回流上下文。
    """
    payload = {"error_code": error_code, "message": (message or "")[:500],
               "retryable": bool(retryable)}
    payload.update(extra)
    return _ToolError(json.dumps(payload, ensure_ascii=False))


# —— schema 瘦身（2026-09-06 路径乙：全量恒注入替代 lite/full 档位）。
# 背景：MCP 工具 description 曾膨胀（历史实测 28k→89k 字符/组），全量 131 工具
# 序列化 108k 字符 ≈ 27k token/轮——而真实对话 98% 计费在输入。档位机制（lite/full）
# 因此而生，但引入「对话中段任务请求锁死在 lite 档」的结构盲区；与其养判定器，
# 不如把 schema 压到不值得降档。瘦身只改「注入呈现」：ToolSpec 原文与注册期
# pydantic 校验模型不受影响——能力/参数校验零损失，仅模型看到的描述变精炼。
_MAX_TOOL_DESC = 200    # 顶层工具说明上限（字符）
_MAX_PROP_DESC = 120    # 参数 description 上限（字符）
_SLIM_DROP_KEYS = ("title", "$schema", "$comment")  # 纯展示冗余键（examples/default 保留供模型参考）


def _slim_json_schema(node: Any) -> Any:
    """递归压缩 JSON Schema：截断全部 description、剔除纯展示键。

    结构键（type/required/enum/items/properties/anyOf/oneOf/...）原样保留——
    参数校验与工具调用契约不因呈现瘦身而改变。
    """
    if isinstance(node, dict):
        out: Dict[str, Any] = {}
        for k, v in node.items():
            if k in _SLIM_DROP_KEYS:
                continue
            if k == "description" and isinstance(v, str):
                v = v if len(v) <= _MAX_PROP_DESC else v[:_MAX_PROP_DESC - 1].rstrip() + "…"
            out[k] = _slim_json_schema(v)
        return out
    if isinstance(node, list):
        return [_slim_json_schema(i) for i in node]
    return node


class ToolRegistry:
    """工具注册器：``@tool`` 装饰器注册；自动提取 JSON Schema；异步 safe_call；tool_call 解析。

    不依赖任何全局状态；所有能力都通过实例方法提供（依赖注入友好）。
    """

    def __init__(self, name: str = "default") -> None:
        self.name = name
        self.revision = 0
        self._tools: Dict[str, ToolSpec] = {}
        self._param_models: Dict[str, Type[BaseModel]] = {}
        # 禁用名单：注册时直接跳过（体验副本/受限实例用，SA_DISABLE_TOOLS 注入）。
        # 放在注册卡点而非调用点——禁用工具完全不进 schema，模型根本看不见。
        self.disabled: set = set()
        # 2026-09-22 性能优化：slimmed schema 缓存（按工具名），避免每次 to_openapi_functions
        # 都递归重建全部工具的 JSON Schema。register/unregister 时自动失效。
        self._schema_cache: Dict[str, Dict[str, Any]] = {}

    # ---------- 注册 ----------

    def register(
        self,
        fn: Callable,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
        schema: Optional[Dict[str, Any]] = None,
        source: Optional[str] = None,
        priority: int = 0,
        read_only: Optional[bool] = None,
        source_version: Optional[str] = None,
    ) -> Callable:
        """注册一个工具函数；返回原函数（可继续当装饰器用）。

        ``schema``：外部 JSON Schema（如 MCP 工具的 ``inputSchema``），提供时
        跳过函数签名/docstring 提取，直接作为参数 Schema 并构建 pydantic 校验模型
        （fn 通常是 ``**kwargs`` 透传函数）。

        ``source``：工具来源标记（如 MCP server 名），供 ``to_openapi_functions``
        按组过滤实现「按需加载」。

        ``priority``：工具优先级，数字越大越排在 tools 列表前面，模型更可能选择。
        核心工具（如 grep_code/read_file_lines/powershell）建议设高优先级（10+）。
        """
        if not callable(fn):
            raise TypeError(f"Tool must be callable, got {type(fn).__name__}")
        tool_name = name or fn.__name__
        if tool_name in self.disabled:
            return fn  # 禁用名单：静默跳过（不进 schema，模型不可见）
        if tool_name in self._tools:
            raise SynapseError(f"Tool '{tool_name}' is already registered")
        if schema is not None:
            # 外部 Schema 模式：fn 为透传函数，参数模型由 JSON Schema 构建
            parameters = dict(schema)
            summary = ""
            args_desc = {}
        else:
            summary, args_desc = _parse_docstring(inspect.getdoc(fn))
            parameters = _build_parameters_schema(fn, args_desc)
        spec = ToolSpec(
            name=tool_name,
            description=description or summary or f"工具 {tool_name}",
            parameters=parameters,
            func=fn,
            source=source,
            priority=priority,
            read_only=read_only,
            source_version=source_version,
        )
        self._tools[tool_name] = spec
        self.revision += 1
        if schema is not None:
            self._param_models[tool_name] = self._model_from_schema(tool_name, schema)
        else:
            self._param_models[tool_name] = self._build_param_model(spec)
        self._schema_cache.pop(tool_name, None)  # 失效 schema 缓存
        return fn

    def tool(self, name: Optional[str] = None, description: Optional[str] = None):
        """装饰器形式：``@registry.tool`` 或 ``@registry.tool(name="...")`` 两种写法均可。"""

        if callable(name) and description is None:
            # @registry.tool 无括号形式：name 实参即被装饰函数
            return self.register(name)

        def decorator(fn: Callable) -> Callable:
            return self.register(fn, name=name, description=description)

        return decorator

    # ---------- 查询 ----------

    def get(self, name: str) -> ToolSpec:
        if name not in self._tools:
            raise SynapseError(f"Unknown tool '{name}' (registered: {sorted(self._tools)})")
        return self._tools[name]

    def get_param_model(self, name: str):
        """返回工具的 pydantic 参数校验模型（未注册返回 None）。"""
        return self._param_models.get(name)

    def tool_source(self, name: str) -> Optional[str]:
        """返回工具所属的 source 组（未注册返回 None）。剪枝兜底用：模型请求了未注入
        Schema 但注册表存在的工具时，据此反查其组并自动激活。"""
        s = self._tools.get(name)
        return s.source if s else None

    def list_tools(self) -> List[ToolSpec]:
        return list(self._tools.values())

    def unregister(self, name: str) -> None:
        """注销指定工具（运行时动态移除 MCP server / 子 Agent 时使用）。"""
        self._tools.pop(name, None)
        self.revision += 1
        self._param_models.pop(name, None)  # 配套清理：漏掉会留孤儿校验模型（内存泄漏）
        self._schema_cache.pop(name, None)  # 失效 schema 缓存

    def to_openapi_functions(self, include: Optional[set] = None) -> List[Dict[str, Any]]:
        """导出为 OpenAI function-calling 风格的 tools 列表。

        ``include``：按需加载——只导出 ``source in include`` 的工具（本地注册的
        ``source=None`` 工具始终导出）；None 表示全量导出。

        2026-09-22 性能优化：每个工具的 slimmed schema 按名缓存，避免每次调用
        都递归重建全部工具的 JSON Schema。
        """
        tools = []
        # 按名称字母排序：稳定、可预测，不做固定优先级干预
        # 模型根据任务场景自己判断用什么工具，TOOL_USAGE_HINT 提供场景引导
        sorted_specs = sorted(self._tools.values(), key=lambda s: s.name)
        for s in sorted_specs:
            if s.source == "_legacy":
                continue
            if include is not None and s.source is not None and s.source not in include:
                continue
            desc = s.description or ""
            if len(desc) > _MAX_TOOL_DESC:
                desc = desc[:_MAX_TOOL_DESC - 1].rstrip() + "…"
            # schema 缓存：命中则直接复用，未命中则构建并缓存
            params = self._schema_cache.get(s.name)
            if params is None:
                params = _slim_json_schema(s.parameters)
                self._schema_cache[s.name] = params
            tools.append({"type": "function", "function": {
                "name": s.name, "description": desc,
                "parameters": params,
            }})
        return tools

    # ---------- 参数校验模型 ----------

    def _build_param_model(self, spec: ToolSpec) -> Type[BaseModel]:
        hints = get_type_hints(spec.func)
        sig = inspect.signature(spec.func)
        fields: Dict[str, Any] = {}
        for pname, param in sig.parameters.items():
            if pname in ("self", "cls"):
                continue
            ann = hints.get(pname, Any)
            if param.default is inspect.Parameter.empty:
                fields[pname] = (ann, ...)
            else:
                fields[pname] = (ann, param.default)
        return create_model(f"ToolParams_{spec.name}", **fields)

    # ---------- 外部 JSON Schema → pydantic 校验模型 ----------

    @staticmethod
    def _py_type_from_json(prop: Dict[str, Any]) -> Any:
        """将 JSON Schema 属性片段映射为 Python 类型（用于外部工具 schema）。"""
        t = prop.get("type")
        if t == "string":
            return str
        if t == "integer":
            return int
        if t == "number":
            return float
        if t == "boolean":
            return bool
        if t == "array":
            return list
        if t == "object":
            return dict
        if "enum" in prop:
            return str
        any_of = prop.get("anyOf")
        if isinstance(any_of, list):
            for sub in any_of:
                if sub.get("type") != "null":
                    return ToolRegistry._py_type_from_json(sub)
        return Any

    @classmethod
    def _model_from_schema(cls, tool_name: str, schema: Dict[str, Any]) -> Type[BaseModel]:
        """由外部 JSON Schema（MCP inputSchema 等）构建 pydantic 参数校验模型。

        模型名带上工具名：多工具校验失败时，pydantic 报错能区分是哪个工具的参数
        （此前统一叫 ``ExternalToolParams``，字段相同的两个工具报错无法定位来源）。
        工具名可能含连字符等非法标识符字符，统一替换为下划线。
        非必填字段用 Optional[X]，允许模型传 None（pydantic v2 的 (X, None) 不是 Optional，
        显式传 None 会校验失败）。
        """
        import typing as _typing
        safe_name = re.sub(r"\W", "_", tool_name) or "tool"
        properties = schema.get("properties", {})
        required = set(schema.get("required", []))
        fields: Dict[str, Any] = {}
        for pname, prop in properties.items():
            py_type = cls._py_type_from_json(prop)
            if pname in required:
                fields[pname] = (py_type, ...)
            else:
                opt_type = _typing.Optional[py_type] if py_type is not None else Any
                fields[pname] = (opt_type, prop.get("default"))
        return create_model(f"{safe_name}_params", **fields)

    @staticmethod
    def _fmt_validation_error(exc: ValidationError) -> str:
        parts = []
        for err in exc.errors():
            loc = ".".join(str(x) for x in err.get("loc", ()))
            parts.append(f"字段[{loc}] {err.get('msg', 'invalid')} (传入值={err.get('input')!r})")
        return "参数校验失败: " + "; ".join(parts)

    _PARAM_ERR_KEYWORDS = ("参数校验失败", "正确参数", "typeerror", "keyword",
                           "argument", "rejected", "missing", "required", "unexpected")

    @staticmethod
    def _classify_error(exc: Exception) -> tuple:
        """错误分类 → (error_code, retryable)。文本关键词兜底识别 MCP 参数类失败。"""
        low = str(exc).lower()
        if isinstance(exc, FileNotFoundError):
            return "not_found", False
        if isinstance(exc, PermissionError):
            return "permission_denied", False
        if isinstance(exc, TimeoutError):
            return "timeout", True
        status = getattr(exc, "status_code", None) or getattr(exc, "status", None) or getattr(exc, "code", None)
        if status == 429:
            return "rate_limited", True
        if status in (401, 403):
            return "permission_denied", False
        if status == 404:
            return "not_found", False
        if isinstance(exc, ConnectionError) or (type(status) is int and status >= 500):
            return "network_error", True
        if any(k in low for k in ToolRegistry._PARAM_ERR_KEYWORDS):
            return "invalid_params", True
        return "tool_error", False

    # ---------- 异步安全调用 ----------

    async def acall_with(self, name: str, args: Dict[str, Any]) -> ToolResult:
        """异步调用工具（dict 传参版，规范入口）：先 pydantic 参数校验，再执行。

        为什么存在：``acall(name, **kwargs)`` 在工具参数也叫 ``name`` 时
        （comfyui 的 fetch_template/run_template/nodes 等）会撞签名——
        ``got multiple values for argument 'name'``。dict 是数据、永不解包
        成形参名，凡调用方手里是 args dict 的一律走本入口。
        """
        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(ok=False, name=name, error=tool_error("unknown_tool", f"Unknown tool '{name}'"))
        kwargs = dict(args or {})
        try:
            model = self._param_models[name]
            validated = model.model_validate(kwargs)
            # exclude_unset：只透传调用方显式提供的参数（外部工具不要塞默认值）
            call_args = validated.model_dump(exclude_unset=True)
            timeout_s = float(os.getenv("SA_TOOL_TIMEOUT") or 0)
            if inspect.iscoroutinefunction(spec.func):
                timeout = asyncio.timeout(timeout_s if timeout_s > 0 else None)
                try:
                    async with timeout:
                        result = await spec.func(**call_args)
                except TimeoutError:
                    if not timeout.expired():
                        raise
                    return ToolResult(ok=False, name=name, error=tool_error(
                        "timeout", f"工具执行超时（{timeout_s:g}s），请先核对实际状态",
                        retryable=spec.read_only is True))
            else:
                # 同步工具丢到线程池执行，避免阻塞事件循环。
                # 工具函数大多是 IO 密集型（文件读写、HTTP、SQLite 查、进程等待），
                # 用默认线程池（默认 = min(32, os.cpu_count() + 4)）足够。
                try:
                    result = await asyncio.wait_for(
                        asyncio.to_thread(spec.func, **call_args),
                        timeout=timeout_s if timeout_s > 0 else None,
                    )
                except asyncio.TimeoutError:
                    return ToolResult(ok=False, name=name, error=tool_error(
                        "tool_timeout",
                        f"工具执行超时（{timeout_s:g}s）；同步工具可能仍在运行，请先核对实际状态",
                        retryable=spec.read_only is True))
            failure = parse_tool_error(result) if isinstance(result, _ToolError) else None
            if failure is not None:
                return ToolResult(ok=False, name=name, error=json.dumps(failure, ensure_ascii=False, default=str))
            return ToolResult(ok=True, name=name, result=result)
        except ValidationError as exc:
            return ToolResult(ok=False, name=name, error=tool_error(
                "invalid_params", self._fmt_validation_error(exc), retryable=True))
        except Exception as exc:  # noqa: BLE001 - 工具异常一律转换为标准化结果
            code, retryable = self._classify_error(exc)
            retry_after = (getattr(exc, "headers", None) or {}).get("Retry-After")
            extra = {"retry_after": retry_after} if code == "rate_limited" and retry_after is not None else {}
            return ToolResult(ok=False, name=name, error=tool_error(
                code, f"{type(exc).__name__}: {exc}", retryable=retryable, **extra))

    async def acall(self, name: str, **kwargs: Any) -> ToolResult:
        """异步调用工具（kwargs 便捷形式）——内部委托 acall_with。

        注意：工具参数里若恰好有叫 ``name`` 的键，请改用 ``acall_with``。
        """
        return await self.acall_with(name, kwargs)

    async def safe_call(self, name: str, **kwargs: Any) -> ToolResult:
        """``acall`` 的语义别名（同步/异步工具均可，参数校验 + 异常捕获）。"""
        return await self.acall(name, **kwargs)

    # ---------- 工具调用文本解析 ----------

    @staticmethod
    def _fix_json_escapes(text: str) -> str:
        """Windows 路径容错：把**非法**转义序列补成合法形式，且不破坏合法转义。

        LLM 常输出单反斜杠路径 ``"D:\\dir"``（``\\d`` 非法，``\\"`` 还会把字符串
        提前闭合），需补成 ``"D:\\\\dir"``。

        原实现 ``re.sub(r'\\(?![\\\\"/bfnrtu])', ...)`` 只做单字符前瞻，不判断该
        反斜杠**本身是否已被转义**：对已经写对的 ``"D:\\\\dir"``，第一个 ``\\`` 因后
        随 ``\\`` 被跳过，第二个 ``\\`` 后随 ``d`` 又被判非法 → 结果变成 ``\\\\\\d``，
        **把正确输入改坏**。故改为逐字符扫描并跟踪转义状态：先成对消费合法转义
        （含 ``\\\\`` 自身与 ``\\uXXXX`` 的 ``\\u`` 前缀），只在真遇到非法转义时才补。
        """
        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if ch != "\\":
                out.append(ch)
                i += 1
                continue
            if i + 1 >= n:
                out.append("\\\\")  # 尾部孤立反斜杠：补成对
                break
            nxt = text[i + 1]
            if nxt in '\\"/bfnrtu':
                # 已是合法转义（含 \\ 自身、以及 \uXXXX 的 \u 前缀）：原样保留
                out.append(ch + nxt)
                i += 2
                continue
            # 非法转义（\d / \s / \w …）：补一个反斜杠，使其表示字面反斜杠
            out.append("\\\\")
            i += 1
        return "".join(out)

    @staticmethod
    def _extract_json(text: str) -> Any:
        """从可能混合自然语言的文本中扫描提取第一个可解码的 JSON 对象。

        逐个 ``{`` 位置尝试 raw_decode，跳过坏起点（比 find/rfind 稳健）。
        """
        decoder = json.JSONDecoder()
        idx = 0
        while True:
            idx = text.find("{", idx)
            if idx == -1:
                return None
            try:
                obj, _ = decoder.raw_decode(text[idx:])
                return obj
            except json.JSONDecodeError:
                idx += 1

    def parse_tool_call(self, text: str) -> ToolCall:
        """解析 LLM 输出中的工具调用 JSON。

        返回约定：``ok=True, name=None`` 表示无工具调用（视为最终回答）；
        ``ok=False`` 表示 JSON 语法错误或引用未知工具（交由 fixer 处理）。
        """
        stripped = text.strip()
        data = self._extract_json(stripped)
        if data is None:
            # Windows 路径容错：单反斜杠导致非法转义 → 补全后重扫
            data = self._extract_json(self._fix_json_escapes(stripped))
        if data is None:
            # 提取不到 JSON：仅当输出"以工具调用形式开头"才算格式错误，
            # 否则（自然语言带花括号/最终回答）一律视为无工具调用
            head = stripped.lstrip()
            looks_like_call = head.startswith("{") and (
                '"action"' in head[:80] or '"name"' in head[:80]
            )
            if looks_like_call:
                return ToolCall(ok=False, name=None, args={}, error="JSONDecodeError: 无法从输出中解析出 JSON 对象")
            return ToolCall(ok=True, name=None, args={}, error=None)
        if not isinstance(data, dict):
            return ToolCall(ok=False, name=None, args={}, error="工具调用必须是 JSON 对象")
        action = data.get("action") or data.get("name")
        if not action:
            return ToolCall(ok=False, name=None, args={}, error="缺少 'action' 字段")
        if action not in self._tools:
            return ToolCall(ok=False, name=action, args={}, error=f"未知工具 '{action}'")
        args = data.get("args") or data.get("arguments") or {}
        if not isinstance(args, dict):
            return ToolCall(ok=False, name=action, args={}, error=f"工具 '{action}' 的 args 必须是对象")
        return ToolCall(ok=True, name=action, args=args, error=None)


