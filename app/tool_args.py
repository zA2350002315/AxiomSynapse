"""tool_args.py — 防御式解析模型返回的 tool_call 参数。

根因：模型（尤其 deepseek-v4-flash）产出的 tool_call arguments 是原始 JSON
字符串，长参数（如生图 prompt）常被 max_tokens 截断或本身非法（未闭合字符串）。
旧代码在 graph_runtime.py / agent_worker.py 直接 ``json.loads(fn["arguments"])``，
遇到非法 JSON 即抛 JSONDecodeError，炸掉整个 llm_node；而节点重试会重跑整轮
LLM 大概率又产出同样的坏 tool call，最终任务失败。

这里统一做容错解析：尽量修复，失败回退空参数并给告警，交由工具执行报错 +
模型下一轮自愈（self-heal loop），不再让单次坏参数拖垮整轮。
"""
from __future__ import annotations

import json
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
