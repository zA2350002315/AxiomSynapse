"""意图 / 写操作判定（单一真源）。"""
from __future__ import annotations

import re
from typing import Any, List, Optional

WRITE_ACTION_HINTS = (
    "create", "update", "cancel", "initiate", "exchange", "return",
    "refund", "delete", "modify", "add", "remove", "submit", "send",
    "apply", "set", "change", "replace", "transfer", "pay", "book",
    "register", "assign", "reset", "order", "write", "insert", "post", "put",
    "edit",  # edit_file（精确替换写工具）
)

QUERY_VERBS = (
    "查", "看", "多少", "剩余", "当前", "有没有", "能不能", "获取", "检查",
    "了解", "今天", "现在",
)

def is_write_action(action: str, sensitive: Optional[set] = None) -> bool:
    """判定某工具调用是否为写/状态变更类（写承诺门 & 图运行时共用）。"""
    if not action:
        return False
    a = action.lower()
    if sensitive and a in {s.lower() for s in sensitive}:
        return True
    tokens = re.split(r"[_\-.]", a)
    first = tokens[0] if tokens else ""
    return any(a == h or first == h or a.startswith(h + "_") for h in WRITE_ACTION_HINTS)

def is_query_request(text: str) -> bool:
    """用户请求是否查询类（查状态/获取信息）——常识问答（地球直径多少）也算查询类，
    但由模型自行决定是否核实（软提醒，误伤无害）。"""
    t = (text or "").lower()
    return any(v in t for v in QUERY_VERBS)

def last_user_text(messages: List[Any]) -> str:
    """从消息序列取最后一条用户消息正文（无则空串）。"""
    if not messages:
        return ""
    for m in reversed(messages):
        getter = getattr(m, "get", None)
        if getter is not None:  # dict-like
            if m.get("role") == "user":
                return str(m.get("content", "") or "")
        elif getattr(m, "role", None) == "user":  # object-like
            return str(getattr(m, "content", "") or "")
    return ""

def read_tool_allowed(tool_name: str, registry) -> bool:
    """判断工具是否为安全只读工具（供程序查询契约与只读子代理检查）。"""
    if not tool_name:
        return False
    try:
        spec = registry.get(tool_name)
    except Exception:
        return False
    return bool(spec and getattr(spec, "read_only", None) is True)
