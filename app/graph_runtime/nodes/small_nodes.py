"""graph_runtime/nodes/small_nodes.py — 轻量收尾/扇出/校验节点。"""
from __future__ import annotations

import asyncio
import logging
from typing import List, Optional

from synapse_agent import SynapseState
from app.graph_runtime.context import NodeContext
from app.services.state_schema import sp
from synapse_agent.keys import NODE_DETAIL_KEY, LAST_TOOL_CALL_KEY
from app.graph_runtime.recovery import execution_summary

logger = logging.getLogger("synapse_agent.graph_runtime.nodes")

async def final_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    """收尾节点：组装 final_output，追加各种守门提示。"""
    _final_text = ""
    for _m in reversed(state.messages):
        if _m.get("role") == "user":
            break  # 到上一条用户消息为止，当前轮结束
        if _m.get("role") != "assistant":
            continue  # tool 消息跳过
        _c = _m.get("content")
        if isinstance(_c, list):
            _c = "".join(p.get("text", "") for p in _c if isinstance(p, dict) and p.get("type") == "text")
        if _c and str(_c).strip():
            _final_text = str(_c)
            break
    state.final_output = _final_text
    if issue := sp.get(state, "_verify_issue"):
        sp.set(state, "_truncated", True)
        state.final_output += f"\n\n⚠ 工具结果尚未通过验收：{issue}"
    sp.set(state, "_compress_count", 0)
    _inc = state.plan_incomplete
    if _inc:
        state.final_output += (
            "\n\n---\n⚠️ 引擎提示：本次任务的执行计划中，"
            f"以下 {len(_inc)} 个步骤未被执行完成：\n"
            + "\n".join(f"- {g}" for g in _inc)
            + "\n（引擎已多次要求继续，模型仍未执行；请确认是否需要补充完成。）"
        )
    _budget_hit = sp.get(state, "_budget_hit")
    if _budget_hit:
        state.final_output += (
            "\n\n---\n⚠️ 任务已达 token 预算上限（SA_MAX_TASK_TOKENS），引擎在此终止。"
            "如需继续：调大该环境变量，或把任务拆小后重试。"
        )
    if sp.get(state, "_unverified_answer"):
        state.final_output += (
            "\n\n---\n⚠️ 引擎提示：本回答包含具体数值/状态断言，但全程未调用工具核实"
            "（引擎已多次拦截无效）；具体信息请验证后再采信。"
        )
    return state

async def verify_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    """记录完整工具批次的确定性验收。"""
    if sp.get(state, "_execution_strategy") is not None:
        summary = execution_summary(state)
        sp.set(state, NODE_DETAIL_KEY, {"type": "verification", **summary})
        return state
    call = sp.get(state, LAST_TOOL_CALL_KEY) or {}
    if not call.get("ok"):
        sp.pop(state, "_verify_issue", None)
        sp.set(state, "_verify_attempts", 0)
        return state
    tool_msgs = [m for m in state.messages if m.get("role") == "tool"]
    text = tool_msgs[-1].get("content", "") if tool_msgs else ""
    issue = ctx._objective_verify(call.get("name", ""), text)
    if issue:
        sp.set(state, "_verify_issue", issue)
        sp.set(state, "_verify_attempts", sp.get(state, "_verify_attempts", 0) + 1)
    else:
        sp.pop(state, "_verify_issue", None)
        sp.set(state, "_verify_attempts", 0)
    return state
