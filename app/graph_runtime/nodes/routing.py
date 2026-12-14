"""graph_runtime/nodes/routing.py — 路由节点与第三方技能调用辅助。"""
from __future__ import annotations

import logging
from typing import Optional

from synapse_agent import SynapseState
from app.services import skills_lib
from app.graph_runtime.context import NodeContext
from app.services.state_schema import (
    sp,
    KEY_DEFERRED_CALLS,
    KEY_PENDING_APPROVAL_NODE,
    KEY_PROGRAM_CALL_PENDING,
)
from synapse_agent.keys import LAST_TOOL_CALL_KEY, TOOL_CALL_KEY

logger = logging.getLogger("synapse_agent.graph_runtime.nodes")


async def route_verify(state: SynapseState, ctx: NodeContext,
                        verify_circuit_break: Optional[callable] = None) -> str:
    """验证门路由：调用 _verify_circuit_break 决定下一步。"""
    if verify_circuit_break:
        return verify_circuit_break(ctx, state)
    return "llm_node"


async def route_approval(state: SynapseState, ctx: NodeContext) -> str:
    """审批路由：审批放行后回到发起审批的节点。"""
    if state.error is not None:
        # reject（HumanApprovalNode 置 error）：整批调用作废，必须清掉待审批
        # 快照与并行批次剩余队列（2026-09-11 Bug1）。否则 _deferred_calls 随
        # checkpoint 残留，后续轮次一旦走到 tool_node（如下一轮任一工具执行后
        # route_tool 见 deferred 非空即回流），被拒绝批次的剩余调用会被静默执行。
        sp.pop(state, TOOL_CALL_KEY, None)
        sp.pop(state, KEY_DEFERRED_CALLS, None)
        sp.pop(state, KEY_PENDING_APPROVAL_NODE, None)
        sp.pop(state, KEY_PROGRAM_CALL_PENDING, None)
        return "__END__"
    # 程序图：审批放行后回到发起审批的程序节点
    sp.set(state, "_approved_call", sp.get(state, TOOL_CALL_KEY))
    _pn = sp.get(state, "_pending_approval_node")
    if _pn is not None:
        sp.pop(state, "_pending_approval_node", None)
        return _pn
    from app.graph_runtime.program_bridge import program_node_cfg, program_successor
    current = sp.get(state, "_program_current")
    node = program_node_cfg(ctx, current)
    if node and node.get("handler") == "approval_node":
        return program_successor(ctx, current) or "__END__"
    sp.set(state, "_approved_call", sp.get(state, TOOL_CALL_KEY))
    # 默认路径：程序图沿边落到声明工具节点执行 tool_call
    _ids = {n.get("id") for n in (ctx.graph_spec or {}).get("nodes", [])
            if isinstance(n, dict)}
    if "tool_node" not in _ids:
        for n in (ctx.graph_spec or {}).get("nodes", []):
            if isinstance(n, dict) and n.get("handler") == "tool_node":
                return str(n.get("id"))
    return "tool_node"


async def route_fan(state: SynapseState, ctx: NodeContext) -> str:
    """fan 路由：汇聚后回 llm 整合最终答复。"""
    return "llm_node"


async def route_planner(state: SynapseState, ctx: NodeContext) -> str:
    """规划器路由：若标注了可并行子任务组，先走 fan_node 并发执行，再回 llm 汇总。"""
    return "fan_node" if state.parallel_groups else "llm_node"


def _thirdparty_skill_call(c: dict) -> bool:
    """技能类调用是否指向 thirdparty 技能（2026-09-11 安全修复）。

    load_skill 与 **run_skill_script** 命中 thirdparty 时一律审批——包括 full
    免审模式（技能脚本=不可信代码执行，docstring 明确要求 agent 层 HITL；
    此前只检查了 load_skill，run_skill_script 仅靠 DEFAULT_SENSITIVE 在
    default/strict 下生效，full 模式可直接执行第三方脚本）。
    查找失败按"非第三方"处理（宁可放行到常规敏感判定，不因库异常误挂起）。
    """
    if c.get("action") not in ("load_skill", "run_skill_script"):
        return False
    _args = c.get("args") or {}
    _sk_name = _args.get("skill_name")
    if not _sk_name:
        return False
    try:
        _sk = skills_lib.get_skill(str(_sk_name))
    except Exception:  # noqa: BLE001
        return False
    return _sk is not None and getattr(_sk, "trust", None) == "thirdparty"


def requires_approval(call, ctx, force_approve):
    agent = getattr(ctx, "agent", None)
    mode = agent.hitl_mode if agent is not None else ctx.hitl_mode
    action = call["action"]
    if action == "subagent":
        from app.tools_builtin.subagent import subagent_needs_approval
        if mode == "strict":
            return True
        if mode == "full":
            return False
        return subagent_needs_approval(call.get("args") or {})
    return (action in force_approve or _thirdparty_skill_call(call)
            or mode == "strict"
            or (mode != "full" and action in ctx.sensitive))


async def route_llm(state: SynapseState, ctx: NodeContext, deps: dict) -> str:
    """LLM 路由：根据 tool_calls / 审批模式 / 程序预算决定下一步。"""
    TOOL_CALL_KEY = deps["TOOL_CALL_KEY"]
    FORCE_APPROVE = deps["FORCE_APPROVE"]
    _program_route_or = deps["_program_route_or"]
    _approval_target = deps["_approval_target"]

    calls = state.tool_calls
    call = sp.get(state, TOOL_CALL_KEY)
    # 程序预算护栏命中：置 done 后走 final_node 收尾
    if sp.get(state, "_budget_hit"):
        state.done = True
        return "final_node"
    # 程序节点：沿显式边路由
    if not (calls or call):
        _pr = _program_route_or(ctx, state, "final_node")
        if _pr is not None:
            return _pr
    if calls:
        pending = list(calls)
        if not any(requires_approval(c, ctx, FORCE_APPROVE) for c in pending):
            return "tool_node"
        sp.set(state, TOOL_CALL_KEY, pending[0])
        sp.set(state, "_deferred_calls", pending[1:])
        state.tool_calls = None
        call = pending[0]
    if call:
        if requires_approval(call, ctx, FORCE_APPROVE) and not sp.get(state, "_subgraph"):
            return _approval_target(ctx, state)
        return "tool_node"
    if state.done:
        return "final_node"
    return "__END__"


async def route_tool(state: SynapseState, ctx: NodeContext, deps: dict) -> str:
    """工具路由：根据审批队列/程序边/失败重规划/验证门决定下一步。"""
    _approval_target = deps["_approval_target"]
    _program_route_or = deps["_program_route_or"]
    LAST_TOOL_CALL_KEY = deps["LAST_TOOL_CALL_KEY"]

    # 程序确定性调用待审批
    if sp.get(state, "_program_call_pending"):
        return _approval_target(ctx, state)
    # 审批串行队列：仍有待执行调用 → 直接续跑 tool_node
    pending = sp.get(state, "_deferred_calls")
    if pending:
        sp.set(state, TOOL_CALL_KEY, pending[0])
        sp.set(state, "_deferred_calls", pending[1:])
        if requires_approval(pending[0], ctx, deps.get("FORCE_APPROVE", {"a2a_delegate"})) and not sp.get(state, "_subgraph"):
            return _approval_target(ctx, state)
        return "tool_node"
    # 程序工具节点：沿显式边路由
    _pr = _program_route_or(ctx, state, "final_node")
    if _pr is not None:
        return _pr
    # U1/U3: 连续失败 / 异常循环 → 改走 planner 重规划
    if ctx.enable_planning and not sp.get(state, "_subgraph"):
        if sp.get(state, "_replan_count", 0) >= ctx.max_replans:
            sp.pop(state, "_force_replan", None)
            sp.pop(state, "_replan_reason", None)
            return "llm_node"
        decisions = (sp.get(state, "_execution_strategy") or {}).get("latest") or []
        if any(item.get("action") == "switch_strategy" for item in decisions):
            from app.graph_runtime.recovery import recovery_feedback
            sp.set(state, "_force_replan", True)
            sp.set(state, "_replan_reason", recovery_feedback(state))
        if sp.get(state, "_force_replan"):
            return "planner_node"
        streak = sp.get(state, "_tool_fail_streak", 0)
        if streak >= ctx.router_fail_threshold:
            sp.set(state, "_force_replan", True)
            sp.set(state, "_replan_reason", (
                f"连续 {streak} 次工具调用失败（最后失败工具："
                f"{sp.get(state, '_last_failed_tool','?')}），"
                f"原策略不可行，请回到规划换一套不同思路与工具。"))
            return "planner_node"
    # U2: 成功工具产出 → 先过客观验证门
    if ctx.enable_verification and sp.get(state, LAST_TOOL_CALL_KEY, {}).get("ok"):
        return "verify_node"
    return "llm_node"
