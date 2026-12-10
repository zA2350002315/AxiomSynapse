"""tool_args.py — 防御式解析模型返回的 tool_call 参数。

根因：模型（尤其 deepseek-v4-flash）产出的 tool_call arguments 是原始 JSON
字符串，长参数（如生图 prompt）常被 max_tokens 截断或本身非法（未闭合字符串）。
旧代码在 graph_runtime.py / agent_worker.py 直接 ``json.loads(fn["arguments"])``，
遇到非法 JSON 即抛 JSONDecodeError，炸掉整个 llm_node；而节点重试会重跑整轮
LLM 大概率又产出同样的坏 tool call，最终任务失败。

这里统一做容错解析：尽量修复，失败回退空参数并给告警，交由工具执行报错 +
模型下一轮自愈（self-heal loop），不再让单次坏参数拖垮整轮。

validate_and_coerce：在 JSON 解析之后、工具执行之前，按工具的 pydantic schema
做强校验。常见类型错误（str→int、str→bool、缺省值）自动修复；无法修复时返回
带字段级错误和期望 schema 的明确信息，引导模型下一轮修正。
"""
from __future__ import annotations

import json
import re
import typing
from typing import Any, Dict, Optional, Tuple


def parse_tool_args(raw: Any, action: str = "") -> Tuple[Dict[str, Any], Optional[str]]:
    """解析 tool_call arguments。返回 ``(args_dict, warning_or_None)``。

    - 已是 dict：直接返回（部分适配器已解析为 dict）。
    - 空 / 非字符串：返回 ``({}, None)``。
    - 合法 JSON：返回解析结果。
    - 非法 / 截断：尝试轻量修复（补闭合引号与括号、单引号转正引号）；
      仍失败则回退 ``{}`` 并返回告警，供引擎注入 scratchpad 让模型重试。
    """
    if isinstance(raw, dict):
        return raw, None
    if not raw or not str(raw).strip():
        return {}, None
    s = str(raw).strip()
    try:
        return json.loads(s), None
    except (json.JSONDecodeError, ValueError):
        pass
    repaired = _repair_json(s)
    if repaired is not None:
        warn = (
            f"工具「{action}」的参数 JSON 已被修复（原输出疑似截断/非法），请确认参数完整"
            if action else
            "参数 JSON 已被修复（原输出疑似截断/非法）"
        )
        return repaired, warn
    warn = (
        f"工具「{action}」的参数 JSON 解析失败（疑似被 max_tokens 截断），已回退空参数，请用更短的 JSON 参数重试"
        if action else
        "参数 JSON 解析失败，已回退空参数"
    )
    return {}, warn


def validate_and_coerce(
    args: Dict[str, Any],
    param_model,
    action: str = "",
) -> Tuple[Dict[str, Any], Optional[str]]:
    """按 pydantic 模型校验并自动修复常见参数错误。

    返回 ``(fixed_args, error_or_None)``。error 为 None 表示校验通过（可能有自动修复）。

    自动修复策略：
    1. 字符串数字 → int/float（如 "5" → 5）
    2. 字符串布尔 → bool（如 "true"/"false"/"1"/"0"）
    3. 缺省值填充，未传入的可选空值保持省略
    4. 多余字段：pydantic 默认忽略 extra（model_config 默认）

    无法修复时返回带字段级错误的明确信息，包含期望类型，引导模型修正。
    """
    if param_model is None:
        return args, None  # 无 schema 的工具（透传型）跳过校验

    # 始终先做激进类型修正（None→默认值、bool→int、枚举别名等），
    # 再走 pydantic 校验。避免 Optional 字段 None 被第一轮放行后流到下游报错。
    fixed_args = _coerce_types(args, param_model)
    fixed_args = {k: v for k, v in fixed_args.items() if v is not _REMOVE_SENTINEL}
    try:
        validated = param_model.model_validate(fixed_args)
        result = {key: value for key, value in validated.model_dump().items()
                  if value is not None or key in validated.model_fields_set}
        if _has_coercion(args, result) or fixed_args != args:
            warn = f"工具「{action}」参数已自动类型修正（{_describe_fixes(args, result)}）"
            return result, warn
        return result, None
    except Exception as e:
        # 第一次校验失败：尝试逐个移除有问题的可选字段，让 pydantic 用默认值
        for fname in list(fixed_args.keys()):
            finfo = param_model.model_fields.get(fname)
            if finfo is None or finfo.is_required():
                continue
            trial = {k: v for k, v in fixed_args.items() if k != fname}
            try:
                validated = param_model.model_validate(trial)
                result = {key: value for key, value in validated.model_dump().items()
                          if value is not None or key in validated.model_fields_set}
                return result, f"工具「{action}」参数 {fname} 非法已移除（用默认值）"
            except Exception:
                continue
        # 仍失败：返回明确的字段级错误
        error_msg = _format_validation_error(e, param_model, action)
        return args, error_msg


def _coerce_types(args: Dict[str, Any], param_model) -> Dict[str, Any]:
    """根据 pydantic 模型的字段类型，手动修复常见类型错误（激进版）。"""
    if not hasattr(param_model, 'model_fields'):
        return args
    result = dict(args)
    for field_name, field_info in param_model.model_fields.items():
        if field_name not in result:
            continue
        value = result[field_name]
        if value is None:
            # None 值一律按类型兜底转换（不区分 optional/必填）：
            # MCP 服务端常因 JSON Schema 标了 optional 但实际不接受 None 而报 400。
            # bool→False, int→0, float→0.0, str→""，未知类型移除参数。
            actual_type = _get_actual_type(field_info.annotation)
            if actual_type is bool:
                result[field_name] = False
            elif actual_type is int:
                result[field_name] = 0
            elif actual_type is float:
                result[field_name] = 0.0
            elif actual_type is str:
                result[field_name] = ""
            else:
                del result[field_name]
            continue
        annotation = field_info.annotation
        # 枚举（Literal）自动匹配：先于 actual_type 检查（Literal 不是 type，actual_type 为 None）
        enum_vals = _get_enum_values(annotation)
        if enum_vals:
            fixed = _match_enum(value, enum_vals, field_name)
            if fixed is not None:
                result[field_name] = fixed
            continue  # 枚举字段已处理，跳过下面的基础类型转换
        # 复合类型（List[T] / Dict[K, V] / 嵌套容器）：递归做元素级类型转换，
        # 提升 MCP 工具复杂参数（如 List[int]、Dict[str,int]）的校验通过率。
        inner = _unwrap_union(annotation)
        if typing.get_origin(inner) in (list, dict):
            result[field_name] = _coerce_container(value, inner)
            continue
        # 获取实际类型（处理 Optional[X] = Union[X, None]）
        actual_type = _get_actual_type(annotation)
        if actual_type is None:
            continue
        # int：激进转换 —— str / bool / float / 任意可转 int 的值
        if actual_type is int:
            if isinstance(value, bool):
                result[field_name] = int(value)  # True→1, False→0
            elif isinstance(value, (int, float)):
                result[field_name] = int(value)  # float 截断
            elif isinstance(value, str):
                try:
                    result[field_name] = int(value.strip())
                except (ValueError, TypeError):
                    try:
                        result[field_name] = int(float(value.strip()))
                    except (ValueError, TypeError):
                        pass
            else:
                try:
                    result[field_name] = int(value)
                except (ValueError, TypeError):
                    pass
        # float：str / int / bool → float
        elif actual_type is float:
            if isinstance(value, bool):
                result[field_name] = float(value)
            elif isinstance(value, (int, float)):
                result[field_name] = float(value)
            elif isinstance(value, str):
                try:
                    result[field_name] = float(value.strip())
                except (ValueError, TypeError):
                    pass
        # str → bool
        elif actual_type is bool and isinstance(value, str):
            low = value.strip().lower()
            if low in ('true', '1', 'yes', 'y'):
                result[field_name] = True
            elif low in ('false', '0', 'no', 'n'):
                result[field_name] = False
        # int/float/bool → str（字段期望字符串但传了非字符串）
        elif actual_type is str and isinstance(value, (int, float, bool)):
            result[field_name] = str(value)
    return result


def _unwrap_union(annotation):
    """剥掉 Optional[X] = Union[X, None]，返回第一个非 None 成员（可为 GenericAlias 容器）。"""
    if typing.get_origin(annotation) is typing.Union:
        for a in typing.get_args(annotation):
            if a is not type(None):
                return a
    return annotation


def _coerce_container(value: Any, inner) -> Any:
    """递归处理 List[T] / Dict[K, V] 及嵌套容器的元素级类型转换。

    只在 value 本身是 list/dict 时逐元素转换；类型不匹配时原样返回，
    永不抛异常（交给后续 pydantic 校验给出清晰错误）。
    """
    origin = typing.get_origin(inner)
    try:
        if origin is list:
            if not isinstance(value, list):
                return value
            args = typing.get_args(inner)
            elem_t = args[0] if args else None
            return [_coerce_value(v, elem_t) for v in value]
        if origin is dict:
            if not isinstance(value, dict):
                return value
            args = typing.get_args(inner)
            key_t = args[0] if len(args) > 0 else None
            val_t = args[1] if len(args) > 1 else None
            # key 也按泛型参数转换（Dict[str,int] 的 key 转 str）；JSON object key
            # 本就是 str，但 MCP 直传 dict / 嵌套参数可能给非 str key，统一归一。
            return {_coerce_value(k, key_t): _coerce_value(v, val_t)
                    for k, v in value.items()}
    except Exception:  # noqa: BLE001 - 任意元素转换失败都保留原值
        return value
    return value


def _coerce_value(value: Any, target) -> Any:
    """对单个元素值做 best-effort 类型转换（供 List/Dict 元素递归使用）。

    - 嵌套容器（List[List[int]] / List[Dict[...]]）继续递归；
    - 标量走 _coerce_scalar_value（含 bool→int、任意值试 int()）；
    - 任何失败都保留原值，不抛异常。
    """
    if value is None or target is None:
        return value
    inner = _unwrap_union(target)
    if typing.get_origin(inner) in (list, dict):
        return _coerce_container(value, inner)
    try:
        return _coerce_scalar_value(value, inner)
    except Exception:  # noqa: BLE001
        return value


def _coerce_scalar_value(value: Any, t) -> Any:
    """把标量值转换成类型 t（int/float/bool/str）。失败时抛异常由调用方兜底。"""
    if not isinstance(t, type):
        return value  # 非具体类型（Literal/Union 残留等）交给 pydantic
    if t is int:
        if isinstance(value, bool):
            return int(value)              # True→1, False→0
        if isinstance(value, (int, float)):
            return int(value)              # float 截断
        if isinstance(value, str):
            s = value.strip()
            try:
                return int(s)
            except (ValueError, TypeError):
                return int(float(s))       # "3.0" → 3
        return int(value)                  # 任意值试 int()
    if t is float:
        if isinstance(value, bool):
            return float(value)
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            return float(value.strip())
        return float(value)
    if t is bool and isinstance(value, str):
        low = value.strip().lower()
        if low in ('true', '1', 'yes', 'y'):
            return True
        if low in ('false', '0', 'no', 'n'):
            return False
        return value
    if t is str and not isinstance(value, str):
        return str(value)
    return value


# 常见参数别名映射（LLM 常传的变体 → 标准枚举值）
_ENUM_ALIASES = {
    "time_range": {
        "24h": "day", "1d": "day", "1day": "day", "past_day": "day", "last_day": "day",
        "last_24_hours": "day", "24_hours": "day", "today": "day",
        "7d": "week", "1w": "week", "1week": "week", "past_week": "week", "last_week": "week",
        "7_days": "week", "this_week": "week",
        "30d": "month", "1m": "month", "1month": "month", "past_month": "month",
        "last_month": "month", "30_days": "month", "this_month": "month",
        "1y": "year", "1year": "year", "past_year": "year", "last_year": "year",
        "12m": "year", "this_year": "year",
        "all": None, "any": None, "": None, "none": None,  # None 表示移除参数
    },
    "search_depth": {
        "basic": "basic", "simple": "basic", "shallow": "basic", "fast": "basic",
        "advanced": "advanced", "deep": "advanced", "thorough": "advanced",
    },
    "topic": {
        "general": "general", "news": "news", "finance": "finance",
    },
}


def _get_enum_values(annotation) -> Optional[tuple]:
    """从类型注解中提取 Literal 枚举值。"""
    import typing
    origin = typing.get_origin(annotation)
    if origin is typing.Literal:
        return typing.get_args(annotation)
    if origin is typing.Union:
        for a in typing.get_args(annotation):
            if typing.get_origin(a) is typing.Literal:
                return typing.get_args(a)
    return None


def _match_enum(value: Any, enum_vals: tuple, field_name: str) -> Optional[Any]:
    """尝试将值匹配到枚举值。返回匹配值或 None（不移除参数）。

    匹配优先级：精确 → 大小写不敏感 → 别名 → 正向包含 → 反向包含 → 去分隔符 → 缩写。
    返回 _REMOVE 哨兵表示应移除该参数（别名映射到 None 时）。
    """
    # 已经是合法值
    if value in enum_vals:
        return None
    if not isinstance(value, str):
        # 非字符串：尝试转字符串后再匹配（如 int 枚举）
        for ev in enum_vals:
            if str(ev) == str(value):
                return ev
        return None
    low = value.strip().lower()
    # 大小写不敏感精确匹配
    for ev in enum_vals:
        if isinstance(ev, str) and ev.lower() == low:
            return ev
    # 别名映射
    aliases = _ENUM_ALIASES.get(field_name, {})
    if low in aliases:
        mapped = aliases[low]
        if mapped is None:
            return _REMOVE_SENTINEL
        if mapped in enum_vals:
            return mapped
    # 分词（整词）匹配：把输入按分隔符切词，任一整词等于枚举值即命中。
    # 用整词而非纯子串，避免 "daytime" 被误匹配成 "day"；
    # 同时支持 "past_week" → 整词 "week" 命中。
    tokens = [t for t in re.split(r"[_\-\s./]+", low) if t]
    for ev in enum_vals:
        if isinstance(ev, str):
            ev_low = ev.lower()
            if ev_low in tokens:
                return ev
            # 枚举值本身多词（如 "past week"）时，逐词比对
            ev_tokens = [t for t in re.split(r"[_\-\s./]+", ev_low) if t]
            if len(ev_tokens) >= 2 and all(t in tokens for t in ev_tokens):
                return ev
    # 去分隔符后匹配（如 "past-week" → "pastweek" 匹配 "pastweek"）。
    # 精确去分隔符匹配保留；模糊子串匹配收紧：枚举值长度>=3 且不是任何其他枚举值
    # 的子串（避免 "daytime" 因 "day" 是其子串而误命中 "day"）。
    low_nosep = low.replace('_', '').replace('-', '').replace(' ', '')
    _ev_nosep_list = [ev.lower().replace('_', '').replace('-', '').replace(' ', '')
                      for ev in enum_vals if isinstance(ev, str)]
    for ev in enum_vals:
        if isinstance(ev, str):
            ev_nosep = ev.lower().replace('_', '').replace('-', '').replace(' ', '')
            if ev_nosep == low_nosep:
                return ev
            # 正向子串：枚举值是输入的子串
            if len(ev_nosep) >= 3 and ev_nosep in low_nosep:
                _others = [o for o in _ev_nosep_list if o != ev_nosep]
                if not any(ev_nosep in o for o in _others):
                    return ev
            # 反向子串：输入是枚举值的子串（同样收紧）
            if len(low_nosep) >= 3 and low_nosep in ev_nosep:
                _others = [o for o in _ev_nosep_list if o != ev_nosep]
                if not any(ev_nosep in o for o in _others):
                    return ev
    # 缩写匹配：取每个枚举值的首字母，与输入比对（如 "dw" → "day" / "week" 取最长匹配）。
    # 收紧：输入长度需 >=3（"wk" 这种 2 字母缩写过短，不应命中 "week"）。
    best_match = None
    best_len = 0
    if len(low) >= 3:
        for ev in enum_vals:
            if isinstance(ev, str):
                abbr = ''.join(w[0] for w in ev.lower().replace('_', ' ').replace('-', ' ').split() if w)
                if abbr and (abbr == low or low.startswith(abbr) or abbr.startswith(low)):
                    if len(ev) > best_len:
                        best_match = ev
                        best_len = len(ev)
    if best_match:
        return best_match
    return None


# 哨兵：表示应移除该参数
_REMOVE_SENTINEL = object()


def _get_actual_type(annotation) -> Optional[type]:
    """从类型注解中提取实际类型（处理 Optional/Union）。"""
    import typing
    origin = typing.get_origin(annotation)
    if origin is typing.Union:
        args = typing.get_args(annotation)
        # 取第一个非 None 的类型
        for a in args:
            if a is not type(None):
                return a if isinstance(a, type) else None
    if isinstance(annotation, type):
        return annotation
    return None


def _has_coercion(original: Dict[str, Any], validated: Dict[str, Any]) -> bool:
    """检查 pydantic 校验是否发生了类型转换。"""
    for k, v in original.items():
        if k in validated and type(v) != type(validated[k]):
            return True
    return False


def _describe_fixes(original: Dict[str, Any], fixed: Dict[str, Any]) -> str:
    """描述自动修复了哪些字段。"""
    fixes = []
    for k, v in original.items():
        if k in fixed and type(v) != type(fixed[k]):
            fixes.append(f"{k}: {type(v).__name__}→{type(fixed[k]).__name__}")
    return ", ".join(fixes) if fixes else "类型修正"


def _format_validation_error(exc: Exception, param_model, action: str) -> str:
    """格式化校验错误，包含字段级问题和期望 schema，引导模型修正。"""
    parts = []
    action_label = f"工具「{action}」" if action else "工具"

    # 提取 pydantic ValidationError 的字段错误
    errors = getattr(exc, 'errors', None)
    if callable(errors):
        try:
            for err in errors():
                loc = ".".join(str(x) for x in err.get('loc', ()))
                msg = err.get('msg', 'invalid')
                input_val = err.get('input', '')
                parts.append(f"字段[{loc}] {msg}（传入={input_val!r}）")
        except Exception as e:
                import logging
                logging.getLogger(__name__).warning("操作失败: %s", e)

    if not parts:
        parts.append(str(exc))

    # 附加期望的必填字段（帮助模型修正）
    required = []
    optional = []
    if hasattr(param_model, 'model_fields'):
        for fname, finfo in param_model.model_fields.items():
            type_name = _type_name(finfo.annotation)
            if finfo.is_required():
                required.append(f"{fname}: {type_name}")
            else:
                default = finfo.default
                optional.append(f"{fname}?: {type_name}（默认={default!r}）")

    schema_hint = ""
    if required:
        schema_hint += f"\n必填参数: {', '.join(required)}"
    if optional:
        schema_hint += f"\n可选参数: {', '.join(optional)}"

    return (f"{action_label}参数校验失败，请修正后重试：\n"
            + "; ".join(parts)
            + schema_hint)


def _type_name(annotation) -> str:
    """获取类型的可读名称。"""
    import typing
    origin = typing.get_origin(annotation)
    if origin is typing.Union:
        args = typing.get_args(annotation)
        names = [_type_name(a) for a in args if a is not type(None)]
        return " | ".join(names) if names else "any"
    if hasattr(annotation, '__name__'):
        return annotation.__name__
    return str(annotation)


def _repair_json(s: str) -> Optional[Dict[str, Any]]:
    """轻量修复常见截断/非法 JSON。无法可靠修复则返回 None。"""
    candidates: list[str] = []
    # 单引号场景（无双引号冲突时）
    if "'" in s and '"' not in s:
        candidates.append(s.replace("'", '"'))
    # 补全被截断的字符串与未闭合括号
    balanced = _balance(s)
    if balanced is not None:
        candidates.append(balanced)
    for c in candidates:
        try:
            obj = json.loads(c)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _balance(s: str) -> Optional[str]:
    """把被截断的 JSON 补成合法结构：闭合未结束的字符串，逆序补闭合括号。"""
    in_str = False
    esc = False
    stack: list[str] = []
    for ch in s:
        if esc:
            esc = False
            continue
        if ch == "\\":
            if in_str:
                esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch in "{[":
            stack.append(ch)
        elif ch == "}":
            if stack and stack[-1] == "{":
                stack.pop()
        elif ch == "]":
            if stack and stack[-1] == "[":
                stack.pop()
    t = s
    if in_str:
        t += '"'  # 闭合被截断的字符串
    for op in reversed(stack):
        t += "}" if op == "{" else "]"
    return t
