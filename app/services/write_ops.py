"""意图 / 写操作判定（单一真源）。

引擎「写承诺门」与图运行时的写工具识别共用同一套判定，避免多处启发式不一致。

- ``is_write_action``：给定工具名，判定是否为写/状态变更类（零额外 token，不调 LLM）。
- ``is_query_request``：给定用户文本，判定是否为查询类请求。
- ``last_user_text``：从消息序列取最后一条用户消息正文（门控复用）。
"""
from __future__ import annotations

import re
from typing import Any, List, Optional

# 写类工具名关键词（覆盖 τ-bench modify_order/cancel_order/refund_payment/
# send_message/set_config/post_message/apply_coupon 及通用写工具）。
# 与 sensitive 集互补（sensitive 偏"敏感"，此集偏"状态变更"）。
# 注意：必须是工具名**首 token（动词）**才命中——只读工具 get_order/calculate_refund/
# address_lookup 的动词是 get/calculate/address，不会误判；set_/post_/apply_ 这类
# 写工具因首 token 即动词而被正确命中。
WRITE_ACTION_HINTS = (
    "create", "update", "cancel", "initiate", "exchange", "return",
    "refund", "delete", "modify", "add", "remove", "submit", "send",
    "apply", "set", "change", "replace", "transfer", "pay", "book",
    "register", "assign", "reset", "order", "write", "insert", "post", "put",
    "edit",  # edit_file（精确替换写工具）
)

# 查询类请求信号词（中英）——与写动词对称，有限通用，不膨胀。
QUERY_VERBS = (
    "查", "看", "多少", "剩余", "当前", "有没有", "能不能", "获取", "检查",
    "了解", "今天", "现在",
)


def is_write_action(action: str, sensitive: Optional[set] = None) -> bool:
    """判定某工具调用是否为写/状态变更类（写承诺门 & 图运行时共用）。

    匹配策略（零额外 token）：
    1. sensitive 集精确匹配（本机写工具，如 write_file）；
    2. 动词 token 匹配：工具名按 ``_``/``-``/``.`` 切 token，hint 必须是其中之一
       **完整 token**（首 token 优先）。既覆盖 ``add_to_cart``，又避免
       ``address_lookup`` 被 "add" 前缀误判、``get_settings`` 被 "set" 误判。
    """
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
