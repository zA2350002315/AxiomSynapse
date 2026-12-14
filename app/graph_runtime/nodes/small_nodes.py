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
    # 安全取最终回复：从后往前找最近的 assistant 消息（role=="assistant"）。
    # 直接取 messages[-1] 有 bug：预算命中/程序路由/步数耗尽时最后一条可能是
    # tool 消息，其 content 是工具返回值（如 "0"/"[]"/"{}"），会被误当 reply。
    # 注意：只取 assistant 消息，绝不能取 user/tool 消息的 content（user 是输入，
    # tool 是工具返回值，都不是模型的最终回复）。
    _final_text = ""
    # 只在当前轮（最后一条 user 消息之后）找 assistant 文本，不跨轮回溯——
    # 否则上一轮的工具返回值（如 "0"/"[]"）会被误当成本轮回复。
    for _m in reversed(state.messages):
        if _m.get("role") == "user":
            break  # 到上一条用户消息为止，当前轮结束
        if _m.get("role") != "assistant":
            continue  # tool 消息跳过
        _c = _m.get("content")
        # content 可能是 content-parts 列表（[{"type":"text","text":"..."}]）
        if isinstance(_c, list):
            _c = "".join(p.get("text", "") for p in _c if isinstance(p, dict) and p.get("type") == "text")
        if _c and str(_c).strip():
            _final_text = str(_c)
            break
    state.final_output = _final_text
    if issue := sp.get(state, "_verify_issue"):
        sp.set(state, "_truncated", True)
        state.final_output += f"\n\n⚠ 工具结果尚未通过验收：{issue}"
    # 任务完成：重置压缩计数（跨轮续跑时保留，正常完成才清零）
    sp.set(state, "_compress_count", 0)
    # 计划未完成（拦截配额用尽后放行）→ 如实追加提示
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
    # 幻觉守门 v2 兜底面：无工具证据的具体断言 → 如实标注「未经查证」
    if sp.get(state, "_unverified_answer"):
        state.final_output += (
            "\n\n---\n⚠️ 引擎提示：本回答包含具体数值/状态断言，但全程未调用工具核实"
            "（引擎已多次拦截无效）；具体信息请验证后再采信。"
        )
    return state


async def fan_node(state: SynapseState, ctx: NodeContext,
                    mark_plan_by_text: Optional[callable] = None) -> SynapseState:
    """fan-out 并行节点：消费 planner 标注的 parallel_groups，每组内子任务并发跑独立子图。"""
    groups = state.parallel_groups
    state.parallel_groups = []
    if not groups:
        return state
    results: List[str] = []
    for group in groups:  # 组间顺序，组内并发
        tasks = [t for t in (group or []) if isinstance(t, str) and t.strip()]
        if not tasks:
            continue
        outs = await asyncio.gather(
            *(ctx._parallel_subrun(state.thread_id, t, budget=max(6, ctx.max_steps // 3) if ctx.max_steps > 0 else 0)
              for t in tasks),
            return_exceptions=True,
        )
        for t, out in zip(tasks, outs):
            if isinstance(out, Exception):
                results.append(f"## 子任务（{t}）\n[执行异常] {type(out).__name__}: {out}")
            else:
                results.append(f"## 子任务（{t}）\n{out}")
                # 子任务在子图里跑，主图 tool_node 看不到 → 主计划要在汇聚时按文本打勾
                if mark_plan_by_text:
                    mark_plan_by_text(state, f"{t}\n{out}")
    sp.set(state, "_parallel_results", results)
    sp.set(state, NODE_DETAIL_KEY, {
        "type": "fan", "groups": len(groups), "tasks": len(results),
    })
    return state


async def verify_node(state: SynapseState, ctx: NodeContext,
                       program_predecessor: Optional[callable] = None) -> SynapseState:
    """记录完整工具批次的确定性验收；程序节点遵守显式条件契约。"""
    # 程序标记 verify 节点：走确定性语义契约（evaluate_condition）
    cfg = sp.get(state, "_node_cfg")
    if cfg and cfg.get("condition") and cfg["condition"] != "verification":
        from app.program.schema import evaluate_condition
        pred = program_predecessor(ctx, cfg.get("id")) if program_predecessor else None
        text = (sp.get(state, "_node_out", {}) or {}).get(pred, "") if pred else ""
        ok, reason = evaluate_condition(cfg["condition"], text)
        if not ok:
            sp.set(state, "_verify_issue", reason or "未通过验证契约")
            sp.set(state, "_verify_attempts", sp.get(state, "_verify_attempts", 0) + 1)
        else:
            sp.pop(state, "_verify_issue", None)
            sp.set(state, "_verify_attempts", 0)
        return state
    if sp.get(state, "_execution_strategy") is not None:
        summary = execution_summary(state)
        if sp.get(state, "_program_current") is not None:
            issues = [check["issue"] for check in summary["verification"]["checks"] if check["issue"]]
            if issues:
                sp.set(state, "_verify_issue", "；".join(issues))
                sp.set(state, "_verify_attempts", sp.get(state, "_verify_attempts", 0) + 1)
            else:
                sp.pop(state, "_verify_issue", None)
                sp.set(state, "_verify_attempts", 0)
        sp.set(state, NODE_DETAIL_KEY, {"type": "verification", **summary})
        return state
    # —— default loop 路径：仅对成功工具产出做客观校验 ——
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
