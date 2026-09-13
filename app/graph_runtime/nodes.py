"""graph_runtime/nodes.py — 图节点函数（闭包解耦后）。

所有节点函数接收 (state, ctx.agent) 参数，不再闭包引用 agent。
在 build_graph 中用 lambda 包装为 (state) -> fn(state, ctx.agent) 保持接口不变。
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from synapse_agent import SynapseState
from app import skills_lib
from app.graph_runtime.context import NodeContext, _ACTIVE_STATE
from app.state_schema import (
    sp,
    KEY_DEFERRED_CALLS,
    KEY_PENDING_APPROVAL_NODE,
    KEY_PROGRAM_CALL_PENDING,
)
from app.config import get_config
from synapse_agent.keys import LAST_TOOL_CALL_KEY, NODE_DETAIL_KEY, TOOL_CALL_KEY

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
            *(ctx._parallel_subrun(state.thread_id, t, budget=max(6, ctx.max_steps // 3))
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
    """客观验证门：对 tool 产出做确定性校验（JSON 合法性、执行失败标记、空结果等）。"""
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
        return state
    # —— default loop 路径：仅对成功工具产出做客观校验 ——
    call = sp.get(state, LAST_TOOL_CALL_KEY) or {}
    if not call.get("ok"):
        return state
    tool_msgs = [m for m in state.messages if m.get("role") == "tool"]
    text = tool_msgs[-1].get("content", "") if tool_msgs else ""
    issue = ctx._objective_verify(call.get("name", ""), text)
    if issue:
        sp.set(state, "_verify_issue", issue)
        sp.set(state, "_verify_attempts", sp.get(state, "_verify_attempts", 0) + 1)
    else:
        sp.pop(state, "_verify_issue", None)
    return state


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
    _pn = sp.get(state, "_pending_approval_node")
    if _pn is not None:
        sp.pop(state, "_pending_approval_node", None)
        return _pn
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
    # U4: 子图禁用人工挂起
    if sp.get(state, "_subgraph"):
        if calls or call:
            return "tool_node"
        return "final_node" if state.done else "__END__"
    if calls:
        pending: list = list(calls)
        needs_approval = False
        for c in pending:
            if c["action"] in FORCE_APPROVE or c["action"] in ctx.sensitive:
                needs_approval = True
                break
            # thirdparty 技能的加载/脚本执行：任何模式都先审批（full 也不豁免）
            if _thirdparty_skill_call(c):
                needs_approval = True
                break
        if not needs_approval:
            return "tool_node"
        sp.set(state, TOOL_CALL_KEY, pending[0])
        sp.set(state, "_deferred_calls", pending[1:])
        state.tool_calls = None
    if call or sp.get(state, TOOL_CALL_KEY):
        call = call or sp.get(state, TOOL_CALL_KEY)
        if call["action"] in FORCE_APPROVE:
            return _approval_target(ctx, state)
        # thirdparty 技能加载/脚本执行：full 模式也不豁免（不可信代码执行）
        if _thirdparty_skill_call(call):
            return _approval_target(ctx, state)
        if ctx.hitl_mode == "full":
            return "tool_node"
        if ctx.hitl_mode == "strict":
            return _approval_target(ctx, state)
        return _approval_target(ctx, state) if call["action"] in ctx.sensitive else "tool_node"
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
    if sp.get(state, "_deferred_calls"):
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


async def planner_node(state: SynapseState, ctx: NodeContext, deps: dict) -> SynapseState:
    """规划（Plan-and-Execute）：首轮把用户目标拆解为执行计划。"""
    build_system_prompt = deps["build_system_prompt"]
    build_planner_prompt = deps["build_planner_prompt"]
    session_io = deps["session_io"]
    validate_json = deps["validate_json"]
    PlannerOutput = deps["PlannerOutput"]
    StructuredOutputError = deps["StructuredOutputError"]
    _NODE_TIMEOUT = deps["_NODE_TIMEOUT"]
    _PLANNER_MAX_TOKENS = deps["_PLANNER_MAX_TOKENS"]
    LAST_MODEL_KEY = deps["LAST_MODEL_KEY"]
    LAST_USAGE_KEY = deps["LAST_USAGE_KEY"]
    NODE_DETAIL_KEY = deps["NODE_DETAIL_KEY"]
    import asyncio, os
    from datetime import date as _date

    if ctx.scene_hint == "dialogue":
        print(f"[planner:{state.thread_id[-8:]}] 跳过规划（scene_hint=dialogue）", flush=True)
        return state
    # 线程级跳过：协作 agent 角色明确，无需预规划拆子任务
    if state.thread_id in getattr(ctx.agent, "_thread_no_plan", set()):
        return state
    force = sp.get(state, "_force_replan")
    if state.plan and not force:  # 修复：plan 默认 [] 而非 None，空列表不应被当成"已有计划"而跳过首轮规划
        return state
    user_msgs = [m for m in state.messages if m.get("role") == "user"]
    if len(user_msgs) > 1 and not force:
        return state
    req = (user_msgs[-1].get("content") or "") if user_msgs else ""
    if not req:
        if force:
            req = sp.get(state, "_replan_reason") or "（基于当前失败状态重新规划）"
        else:
            return state
    try:
        _avail = sorted({
            str(spec.name) for spec in ctx.registry.list_tools()
            if str(spec.name) and not str(spec.name).startswith("_")
        })
        _pmsgs: list = []

        # 重规划压缩（仅 force 路径）：保留用户目标与"最近一次工具结果"，
        # 把更早的工具输出与过长内容截断，避免大块历史 JSON 白烧 prompt。
        # 首轮规划（state.messages 仅当前请求）不受影响。
        def _slim_history(msgs: list) -> list:
            _KEEP_LAST_CAP, _OLD_TOOL_CAP, _GENERAL_CAP = 1200, 300, 1500
            _last_tool = -1
            for _i, _m in enumerate(msgs):
                if _m.get("role") == "tool":
                    _last_tool = _i
            _out = []
            for _i, _m in enumerate(msgs):
                _m = dict(_m)  # 浅拷贝，绝不回写 state
                _role = _m.get("role")
                _cap = (_KEEP_LAST_CAP if _i == _last_tool else _OLD_TOOL_CAP) \
                    if _role == "tool" else _GENERAL_CAP
                _c = _m.get("content")
                if isinstance(_c, str) and len(_c) > _cap:
                    _m["content"] = _c[:_cap] + f"…（已截断，原 {len(_c)} 字）"
                _out.append(_m)
            return _out

        _pmsgs.append({"role": "system", "content": build_system_prompt(
            ctx._active_model(), _date.today())})
        _skdir = ctx._skill_directory()
        if _skdir:
            _pmsgs.append({"role": "system", "content": _skdir})
        _cat = ctx._catalog_prompt(state.thread_id)
        if _cat:
            _pmsgs.append({"role": "system", "content": _cat})
        _pmsgs.extend(_slim_history(state.messages) if force else state.messages)
        _pmsgs.append({"role": "system", "content": build_planner_prompt(", ".join(_avail))})
        _req_msg = f"用户请求：{req}"
        if force:
            _req_msg += (f"\n\n⚠ 重规划触发（前次执行连续失败或陷入循环，已强制回到规划）："
                         f"{sp.get(state, '_replan_reason', '')}。"
                         "请换一套明显不同的策略与工具，不要重复刚才失败的路径；"
                         "优先参考上方『突触路径健康度』里成功率高的工具。")
        _pmsgs.append({"role": "user", "content": _req_msg})
        _pmsgs = session_io.repair_tool_pairs(_pmsgs)
        try:
            if _NODE_TIMEOUT > 0:
                async with asyncio.timeout(_NODE_TIMEOUT):
                    r = await ctx.router.chat(_pmsgs, model=ctx._active_model(),
                                                max_tokens=_PLANNER_MAX_TOKENS)
            else:
                r = await ctx.router.chat(_pmsgs, model=ctx._active_model(),
                                            max_tokens=_PLANNER_MAX_TOKENS)
        except asyncio.TimeoutError:
            print(f"[planner:{state.thread_id[-8:]}] 规划 LLM 超时，跳过规划", flush=True)
            sp.set(state, "_planner_timeout", True)
            return state
        sp.set(state, LAST_MODEL_KEY, ctx._active_model())
        if getattr(r, "usage", None):
            sp.set(state, LAST_USAGE_KEY, r.usage)
            _u = r.usage
            _cr = (_u.get("cache_read_tokens") or _u.get("prompt_cache_hit_tokens")
                   or (_u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
            print(f"[planner:{state.thread_id[-8:]}] in={_u.get('prompt_tokens')} "
                  f"out={_u.get('completion_tokens')} 命中={_cr} "
                  f"单次命中率={round(100 * (_cr or 0) / max(1, (_u.get('prompt_tokens') or 1)), 1)}%", flush=True)
        data = validate_json(r.content or "", PlannerOutput)
        steps = []
        if data.needed:
            for s in (data.steps or [])[:6]:
                if isinstance(s, dict):
                    goal = str(s.get("goal", "")).strip()
                    tool = str(s.get("action", "") or s.get("tool", "")).strip()
                    raw_et = s.get("expect_tools")
                    if isinstance(raw_et, str):
                        raw_et = [raw_et]
                    expect = [
                        str(t).strip() for t in (raw_et or [])
                        if str(t).strip() in _avail
                    ]
                else:
                    goal = str(s).strip()
                    tool = ""
                    expect = []
                if goal:
                    steps.append({
                        "goal": goal,
                        "tool": tool,
                        "expect_tools": expect,
                        "done": not expect,
                    })
        if steps:
            state.plan = steps
            try:
                _factor = float(get_config().graph.step_budget_factor)
                _need = int(len(steps) * _factor)
                if _need > state.max_steps:
                    print(f"[budget:{state.thread_id[-8:]}] 步数预算自适应 "
                          f"{state.max_steps} → {_need}（计划 {len(steps)} 步 × {_factor:g}）", flush=True)
                    state.max_steps = _need
            except Exception:
                pass
            state.plan_origin = next(
                (m.get("content", "") for m in reversed(state.messages)
                 if m.get("role") == "user"), "")
        print(f"[planner:{state.thread_id[-8:]}] needed={bool(steps)} 步骤={len(steps)}", flush=True)
        pgs = getattr(data, "parallel_groups", None)
        if isinstance(pgs, list):
            clean = [
                [str(t).strip() for t in g if isinstance(t, str) and str(t).strip()]
                for g in pgs if isinstance(g, list)
            ]
            clean = [g for g in clean if g]
            if clean:
                state.parallel_groups = clean
        if force:
            sp.pop(state, "_force_replan", None)
            sp.pop(state, "_replan_reason", None)
            state.parallel_groups = []
            sp.set(state, "_tool_fail_streak", 0)
            sp.set(state, "_replan_count", sp.get(state, "_replan_count", 0) + 1)
        sp.set(state, NODE_DETAIL_KEY, {
            "type": "plan",
            "steps": steps,
            "needed": bool(steps),
        })
    except StructuredOutputError as exc:
        sp.pop(state, "_force_replan", None)
        sp.pop(state, "_replan_reason", None)
        state.parallel_groups = []
        sp.set(state, NODE_DETAIL_KEY, {
            "type": "plan", "steps": [], "needed": False,
            "error": f"规划输出结构漂移（{str(exc)[:60]}），已跳过规划",
        })
    except Exception as exc:
        sp.pop(state, "_force_replan", None)
        sp.pop(state, "_replan_reason", None)
        state.parallel_groups = []
        print(f"[planner:{state.thread_id[-8:]}] ⚠ 规划降级: {type(exc).__name__}: {exc}", flush=True)
    return state


_PROG_TMPL_RE = __import__("re").compile(r"\{\{\s*([^{}]+?)\s*\}\}")


def _render_program_args(value, node_out: dict):
    """程序工具节点参数渲染：把 ``{{node.output}} / {{node}}`` 替换为上游节点产出。

    递归处理 str/dict/list；未命中的占位符原样保留（fail-loud，便于发现断链）。
    """
    if isinstance(value, str):
        def _sub(m):
            key = m.group(1).strip()
            if key.endswith(".output"):
                key = key[: -len(".output")]
            return str(node_out.get(key, m.group(0)))
        return _PROG_TMPL_RE.sub(_sub, value)
    if isinstance(value, dict):
        return {k: _render_program_args(x, node_out) for k, x in value.items()}
    if isinstance(value, list):
        return [_render_program_args(x, node_out) for x in value]
    return value


async def llm_node(state: SynapseState, ctx: NodeContext, deps: dict) -> SynapseState:
    """LLM 节点：消息组装、前缀缓存、动态注入、流式生成、工具调用解析。"""
    TOOL_CALL_KEY = deps["TOOL_CALL_KEY"]
    build_system_prompt = deps["build_system_prompt"]
    apply_injections = deps["apply_injections"]
    ENGINE_WARNS_KEY = deps["ENGINE_WARNS_KEY"]
    _RETRIEVAL_COUNT = deps["_RETRIEVAL_COUNT"]
    _RETRIEVAL_MAX = deps["_RETRIEVAL_MAX"]
    _RETRIEVAL_HINTED = deps["_RETRIEVAL_HINTED"]
    _is_retrieval_tool = deps["_is_retrieval_tool"]
    NODE_DETAIL_KEY = deps["NODE_DETAIL_KEY"]
    session_io = deps["session_io"]
    _program_data_sources = deps["_program_data_sources"]
    _NODE_TIMEOUT = deps["_NODE_TIMEOUT"]
    LAST_MODEL_KEY = deps["LAST_MODEL_KEY"]
    LAST_USAGE_KEY = deps["LAST_USAGE_KEY"]
    LAST_INPUT_KEY = deps["LAST_INPUT_KEY"]
    LAST_OUTPUT_KEY = deps["LAST_OUTPUT_KEY"]
    _preview_input = deps["_preview_input"]
    parse_tool_args = deps["parse_tool_args"]
    _INTENT_GATED_GROUPS = deps["_INTENT_GATED_GROUPS"]
    _GATED_DENIAL_LIMIT = deps["_GATED_DENIAL_LIMIT"]
    _GATED_INTENT_HINT = deps["_GATED_INTENT_HINT"]
    _has_intent_signal = deps["_has_intent_signal"]
    _last_user_text = deps["_last_user_text"]
    _REASONING_FALLBACK = deps["_REASONING_FALLBACK"]
    _answer_quality_gate = deps["_answer_quality_gate"]
    import asyncio, os, time, hashlib, json
    sp.pop(state, TOOL_CALL_KEY, None)  # 清上一轮残留（reject 等场景）
    state.tool_calls = None  # 并行调用残留同理
    # 前缀缓存优化（DeepSeek 按前缀命中）：所有「稳态大块」必须集中在最前、
    # 且每轮一致，历史居中，每轮变化的动态注入全部挪到消息末尾。
    # 稳态大块 = system(+规则) + 技能目录 + 工具组目录（三者集稳定，放最前构成
    # 可复用缓存前缀）；历史居中；记忆/计划/经验/捷径等每轮易变内容沉到末尾。
    # 注意：工具的 JSON Schema（tools 参数）排在 messages 之后，前缀一旦在
    # system 后分叉就永不命中——故单条新消息的命中上限由「稳态前缀体量」决定，
    # 真正高命中（60-80%）出现在同 thread 多轮（历史作为相同前缀不断累积）。
    msgs = []
    # 程序节点标记：_node_cfg 由 _wrap_program_node 仅对 __program__ 节点注入，
    # 默认 loop（含 run_baseline）永不带 → 精准区分「程序节点 vs 默认 loop」，
    # 不被 _in_program_run（baseline 也置 True 仅用于抑制路由）干扰。
    _is_program_node = bool(sp.get(state, "_node_cfg"))
    # msgs[0] = SYSTEM_PROMPT（会话内逐字节稳定，前缀可最大化缓存命中）。
    # V2：环境事实（日期/模型/工作区）由 build_system_prompt 按会话格式化——
    # 同一天 + 同模型内逐字节一致，不破坏「SYSTEM_PROMPT + 技能目录 + 工具目录
    # + 历史」稳定缓存前缀；跨天/切模型时前缀重置一次（本来就该重置）。
    # 规则文本是动态内容（规则增删即变）→ 不拼进 msgs[0]，统一挪到消息末尾注入
    # （见下方「规则注入」块）。
    from datetime import date as _date

    msgs.append({"role": "system", "content": build_system_prompt(
        ctx._active_model(), _date.today())})
    # 程序节点：工具已编译固定，无需 skills/工具目录文本前缀（避免冗余膨胀，
    # 与下方 tools schema 同理）——跳过这段稳态目录注入。
    if not _is_program_node:
        # 技能目录（机制层技能意识）：技能集稳定 → 每轮注入固定前缀最前段，
        # 最大化缓存命中（命中后按 1/30 价计费，重发成本极低）。
        # 关键：必须「每轮」注入（不可仅首轮），否则非首轮请求的前缀与首轮不一致，
        # 缓存前缀断裂 → 命中率跌回仅 system 段。
        _skdir = ctx._skill_directory()
        if _skdir:
            msgs.append({"role": "system", "content": _skdir})
        # 工具组目录：同样稳态 → 每轮注入固定前缀（早于历史），与技能目录共同
        # 构成可复用缓存前缀。放历史之前，避免被历史分叉切断。
        catalog = ctx._catalog_prompt(state.thread_id)
        if catalog:
            msgs.append({"role": "system", "content": catalog})
    # —— 历史消息居中：稳定前缀的主体（同 thread 多轮时前缀不断累积），
    # 必须早于所有动态注入 ——
    # 程序节点上下文瘦身：历史中的 tool 消息已通过 _node_out 总线显式注入，
    # 此处丢弃 tool 消息避免重复膨胀（33k 输入的主要来源之一）。
    if _is_program_node:
        _hist_kept = [m for m in state.messages if m.get("role") != "tool"]
        msgs.extend(_hist_kept)
    else:
        msgs.extend(state.messages)
    # token 预算哨兵：L1 trim_history + L2 compress_history 仍超限时触发 context_reset（终极兜底）
    if not sp.get(state, "_subgraph"):
        msgs = await session_io.maybe_compress_budget(ctx.agent, state, msgs)
    # —— 动态注入管道（统一调度）：memory/resume/plan/hist_summary 四类块
    # 按注册顺序沉尾注入；相关性门控
    # （参考类 rel>0 才注入）与生命周期（plan 绑定发起请求、无关即归档）
    # 统一收口在 app/injection.py。新增注入源 = 注册一个块，不再改本文件。
    tail_sizes: dict[str, int] = {}  # T0 遥测：各动态尾巴段 char 数
    tail_sizes.update(apply_injections(ctx.agent, state, msgs))
    # 2026-09-03：anomaly_warning / explore_nudge / verify_warnings 三条杂音注入
    # 通道已移除（用户拍板"引擎提醒画蛇添足"）——纠偏提醒放大表演性修订，实测反效果。
    # 2026-09-06：_check_anomaly 的软提示字段写入与 _SEM_HIT_MIN 档同步清除（死代码），
    # 只保留止损硬锁副作用（_stop_lock 拒绝执行）——见 agent_engine._check_anomaly。
    # ① 重复调用改道：同工具 + 同参数连打 ≥3 次 = 死循环（弱模型最常见的步数黑洞）。
    # 只在同一签名上触发一次，避免自己变成新的循环。
    _sigs = sp.get(state, "_recent_tool_sigs") or []
    if len(_sigs) >= 3 and _sigs[-1] == _sigs[-2] == _sigs[-3] \
            and sp.get(state, "_dup_sig") != _sigs[-1]:
        sp.set(state, "_dup_sig", _sigs[-1])
        _dup_tool = _sigs[-1].split("|", 1)[0]
        sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
            f"引擎拦截：{_dup_tool} 已用相同参数连续调用 3 次，已要求换思路")
        print(f"[dup:{state.thread_id[-8:]}] 重复调用检测命中 {_dup_tool}，注入改道提示", flush=True)
        msgs.append({"role": "system", "content": (
            f"⚠ 你已经用**完全相同的参数**连续调用 {_dup_tool} 三次——再调一次也不会有新结果。\n"
            "立刻改道：① 换参数（更精确的关键词/路径/范围）；② 换工具；③ 如果已有足够信息，"
            "直接给出阶段性结论，不要继续探索。")})
    # 思考循环打破：同一段思考连续3次相同 -> 强制模型停止重复、立即行动
    if sp.get(state, "_break_thinking_loop"):
        sp.pop(state, "_break_thinking_loop", None)
        print(f"[think-loop:{state.thread_id[-8:]}] 注入打破循环指令", flush=True)
        msgs.append({"role": "system", "content": (
            "[警告] 你已经连续重复了相同的思考内容，继续思考不会产生新结果。"
            "立刻行动：1) 如果已有可用信息，直接调用工具执行；"
            "2) 如果工具被锁定，换用其他可用工具；"
            "3) 如果信息足够，直接给出最终回答。不要再次重复刚才的思考。")})
    # ② 剩余步数提示：末段预算显式告知，让模型自己收敛（弱模型尤其吃这一套）。
    # 只注入一次，避免每步重复占用上下文。
    try:
        # 阈值按"剩余步数"算（不是百分比）：小预算下 llm_node 实际只会跑到
        # max_steps-1 步，百分比阈值永远够不着，提示形同虚设。
        _left = state.max_steps - state.step_count
        if _left > 0 and _left <= max(2, int(state.max_steps * 0.3)) \
                and not sp.get(state, "_step_budget_hinted"):
            sp.set(state, "_step_budget_hinted", True)
            print(f"[budget:{state.thread_id[-8:]}] 剩余步数提示：还剩 {_left} 步", flush=True)
            msgs.append({"role": "system", "content": (
                f"⚠ 本轮执行预算只剩 {_left} 步（上限 {state.max_steps}）。"
                "请立刻收敛：优先产出已有进展的阶段性结论，不要再开启新的探索分支；"
                "确实还没做完的部分，说明清楚还差什么（用户可回复「继续」从断点续跑）。")})
    except Exception:  # noqa: BLE001 - 预算提示失败不影响主流程
        pass
    # 反思修订注入：随 Reflexion 下线一并移除（reflection_issues 不再有产生源）
    # U4: 并行子任务结果汇总注入（fan_node 已完成并发执行，这里让 LLM 直接整合）
    pr = sp.get(state, "_parallel_results")
    if pr:
        pr_text = "\n\n".join(pr)
        msgs.append({"role": "system", "content":
                     "以下并行子任务已完成，请据此直接整合出最终答复（不要重复执行子任务）：\n" + pr_text})
        sp.pop(state, "_parallel_results", None)
    if tail_sizes:
        _ts = " ".join(f"{k}={v}" for k, v in tail_sizes.items())
        _p0 = len(msgs[0].get("content", "")) if msgs else 0
        _p1 = len(msgs[1].get("content", "")) if len(msgs) > 1 else 0
        _p2 = len(msgs[2].get("content", "")) if len(msgs) > 2 else 0
        print(f"[tail_sizes:{state.thread_id[-8:]}] {_ts} | total_dynamic={sum(tail_sizes.values())} | prefix sys={_p0} skillcat={_p1} toolcat={_p2}", flush=True)
    import hashlib as _hl, json as _json
    def _md5(s): return _hl.md5(str(s).encode("utf-8")).hexdigest()[:8]
    _prefix_blob = (msgs[0].get("content", "") if msgs else "") + (msgs[1].get("content", "") if len(msgs) > 1 else "") + (msgs[2].get("content", "") if len(msgs) > 2 else "")
    _hist_blob = _json.dumps(state.messages, ensure_ascii=False)
    _hist_head_blob = _json.dumps(state.messages[:24], ensure_ascii=False)  # 锚头（frozen anchor=12轮×2）
    _tools_blob = _json.dumps(ctx._build_tools(state.thread_id), ensure_ascii=False)
    print(f"[preq:{state.thread_id[-8:]}] prefix_md5={_md5(_prefix_blob)} hist_head_md5={_md5(_hist_head_blob)} hist_md5={_md5(_hist_blob)} hist_len={len(_hist_blob)} tools_md5={_md5(_tools_blob)} tools_len={len(_tools_blob)}", flush=True)
    cb = ctx._stream_cb_ctx.get()
    cb_r = ctx._reasoning_cb_ctx.get()
    if sp.get(state, "_subgraph"):
        cb = None  # 子图运行：不向上层主图 SSE 抛 token（避免污染主对话流）
        cb_r = None
    # 发送边界最后护栏：强制 function-calling 配对不变量。并行调用 + 审批/中断
    # 恢复可能留下半配对历史（assistant(tool_calls) 后只跟部分 tool 响应），
    # 历史压缩边界也可能切出孤立 tool 消息——任何不配对都会让 LLM 返回 400，
    # 此处统一修复（剥离不完整的 tool_calls / 丢弃孤立 tool 消息），保证可发送。
    msgs = session_io.repair_tool_pairs(msgs)
    # 程序节点：用节点声明的 prompt 作为本轮任务指令（覆盖默认 loop 的 user turn）。
    # 仅注入到本次请求的 msgs，不写回 state.messages，避免跨节点/重试累积污染历史。
    _nc = sp.get(state, "_node_cfg") or {}
    _np = _nc.get("prompt") if isinstance(_nc, dict) else None
    if _np:
        msgs.append({"role": "user", "content": str(_np)})
    # 程序数据流（Gap 1 伴随）：确定性工具产出经 _node_out 总线流动——其 tool 消息
    # 无配对 assistant（repair_tool_pairs 发送前会剥除），故把上游数据源节点的产出
    # 显式注入本次请求（verify/approval 是"门"不是"源"，上溯其前驱）。
    if _is_program_node:
        _outs = sp.get(state, "_node_out") or {}
        # 上下文瘦身：每个上游节点产出截断到 _PROG_NODE_OUT_MAX chars，
        # 大文本（fetch 网页/大文件）避免单请求输入膨胀到 33k+ 导致超时。
        _PROG_NODE_OUT_MAX = int(os.environ.get("SA_PROG_NODE_OUT_MAX", "6000"))
        def _truncate(text: str, limit: int) -> str:
            if len(text) <= limit:
                return text
            # 保留前 70% + 后 30%，中间用省略标记，首尾信息都不丢
            head = int(limit * 0.7)
            tail = limit - head - 60  # 60 chars 给省略标记
            return (text[:head]
                    + f"\n\n... [已截断：原文 {len(text)} 字符，仅保留首尾共 {limit} 字符] ...\n\n"
                    + text[-tail:])
        _chunks = []
        for _sid in _program_data_sources(
                ctx, _nc.get("id") if isinstance(_nc, dict) else None):
            if _outs.get(_sid):
                _raw = str(_outs[_sid])
                _truncated = _truncate(_raw, _PROG_NODE_OUT_MAX)
                _chunks.append(f"[上游节点 {_sid} 产出]\n{_truncated}")
        if _chunks:
            msgs.append({"role": "user", "content": "\n\n".join(_chunks)})
    # 生成（含拒绝检测纠正循环）：模型短句拒绝且未尝试工具 → 注入纠正提示重答一次
    # （机制层兜底 LLM 的"有工具却说做不到"默认行为；提示词只留通用原则）
    _m = ctx._active_model()
    # 模型选择唯一来源 = 配置链路（ctx._active_model：请求 model > 配置
    # default_model）。程序工件曾支持 tier→模型档位映射（tier=strong →
    # doubao-seed-2.0-pro），2026-09-06 按用户拍板移除：编译器/程序不该自选
    # 模型（tier 档实测选中上游超时的模型且违背"模型全链路配置驱动"铁律），
    # NodeSpec.tier 字段保留仅为旧工件 JSON 解析兼容，运行期零消费。
    result = None  # 初始化：3 次 LLM 调用全超时后仍为 None，据此优雅降级
    # 程序 llm 节点：产出会被下游节点逐字消费（写文件/再推理），只输出被要求的内容本身——
    # 不要解释、不要 markdown 代码围栏、不要前后缀寒暄，否则元文本会被原样写进产物。
    if _is_program_node:
        msgs.append({"role": "system", "content":
            "你是程序图中的一个处理节点，你的输出会被系统直接交给下一个节点逐字使用，"
            "不会有人阅读你的解释。因此只输出最终需要的内容本身：不加开场白/结语，"
            "不用代码围栏，不重复题目，直接给出结果。"})
    for _attempt in range(3):
        _t0 = time.time()
        if cb:
            cb("")  # 轮次重置标记：前端清空上一轮的流式累积（每次生成都从零显示）
            if cb_r:
                cb_r("")  # 思考段重置：新一轮 LLM 的 reasoning 独立成段（2026-09-06）
        # 2026-09-06 路径乙：lite/full 档位移除，恒注入瘦身后全量 schema
        # （synapse_agent/tools.py 出口 _slim_json_schema：~108k → ~30k 字符）。
        # 程序节点同走全量——档位差异已不值得维护两套路径。
        _tools_for_round = ctx._build_tools(state.thread_id)
        # 程序图 llm 节点：工具一律由独立 tool 节点经声明式边执行，llm 只做推理/文本——
        # 摘除 schema，防止末步 llm 自发重发工具调用形成自我循环（实测统计任务已写出
        # 正确报告却反复 write_file 空转 29+ 步）。
        if _is_program_node:
            _tools_for_round = []
        _round_extra_body = None
        # 纯对话(Ask)模式：摘除全部工具 schema，模型只能用文本作答（零副作用）；提示只注入一次
        if sp.get(state, "_chat_only"):
            _tools_for_round = []
            if session_io._active_is_local(ctx.agent):
                _round_extra_body = {"chat_template_kwargs": {"enable_thinking": False}}
            if not sp.get(state, "_chat_only_hinted"):
                sp.set(state, "_chat_only_hinted", True)
                msgs.append({"role": "system", "content":
                    "当前为纯对话模式：不要调用任何工具、不要读写文件，直接用自然语言简洁回答。"})
        # 检索收敛（第 2 档）：检索累计达上限 → 摘除全部检索工具，从机制层
        # 阻断“换词反复查询”；并注入一次收敛提示引导直接执行/结题。
        if _tools_for_round and sp.get(state, _RETRIEVAL_COUNT, 0) >= _RETRIEVAL_MAX:
            _tools_for_round = [t for t in _tools_for_round
                                if not (t.get("function", {}).get("name") or "")
                                .startswith(("search_", "fetch_", "query_", "lookup_", "find_"))
                                and not _is_retrieval_tool(t.get("function", {}).get("name") or "")]
            if not sp.get(state, _RETRIEVAL_HINTED):
                sp.set(state, _RETRIEVAL_HINTED, True)
                _has_web = any(
                    (t.get("function", {}).get("name") or "").startswith(("tavily_", "web_", "search_web"))
                    for t in (_tools_for_round or [])
                )
                _extra = (
                    "若确实拿不准且答案需最新信息，可改用 tavily_search / 联网工具查询一次，"
                    "不要再反复检索本地资源。"
                    if _has_web else "若确需补数，请基于已有结果推理出答案。")
                msgs.append({"role": "system", "content": (
                    f"⚠ 你已经进行了 {_RETRIEVAL_MAX} 次检索类查询，尚未获得新的关键信息——"
                    "按当前掌握的信息直接进入下一步（生成/执行/作答）。不要再换关键词检索同一主题，"
                    + _extra)})
        if cb:
            # 流式：最终回答轮 token 实时上抛；工具调用轮只在 adapter 内聚合、不流式
            # 节点级超时护栏（2026-09-04）：包裹 LLM 调用，上游拥堵时不再无限挂起整图。
            # 超时注入一次提示并重试；3 次全超时由循环结束后的 result is None 守卫优雅降级。
            _call = ctx.router.stream_chat
            _call_kwargs = {"messages": msgs, "model": _m, "tools": _tools_for_round,
                            "on_token": cb, "on_reasoning": cb_r,
                            "extra_body": _round_extra_body}
        else:
            _call = ctx.router.chat
            _call_kwargs = {"messages": msgs, "model": _m, "tools": _tools_for_round,
                            "extra_body": _round_extra_body}
        try:
            if _NODE_TIMEOUT > 0:
                async with asyncio.timeout(_NODE_TIMEOUT):
                    result = await _call(**_call_kwargs)
            else:
                result = await _call(**_call_kwargs)
        except asyncio.TimeoutError:
            print(f"[llm:{state.thread_id[-8:]}] 节点超时（>{_NODE_TIMEOUT:.0f}s），注入提示重试",
                  flush=True)
            sp.set(state, "_llm_timeout", True)
            msgs.append({"role": "system", "content":
                "⚠ 模型响应超时，请直接基于已有信息给出简短回答，或说明需要稍后重试，不要继续等待。"})
            continue
        except Exception as exc:  # noqa: BLE001 - API 错误/上下文超限等必须捕获，否则整图崩溃前端转圈
            err_msg = f"{type(exc).__name__}: {exc}"
            print(f"[llm:{state.thread_id[-8:]}] 调用异常: {err_msg}", flush=True)
            # 上下文超限：不再重试（重试也会超限），标记后跳出循环由后续降级处理
            if "context" in err_msg.lower() and ("length" in err_msg.lower() or "exceed" in err_msg.lower() or "window" in err_msg.lower()):
                sp.set(state, "_context_overflow", True)
                sp.set(state, "_llm_error", err_msg)
                break
            # 其他错误：重试（最多3次循环控制）
            sp.set(state, "_llm_error", err_msg)
            if _attempt < 2:
                msgs.append({"role": "system", "content":
                    f"⚠ 模型调用出错（{type(exc).__name__}），请简化回答后重试。"})
                continue
            break
        # 记录本轮实际使用的模型（供 node_end 透传到前端计费，避免事后按 UI 选中模型误算）
        sp.set(state, LAST_MODEL_KEY, _m)
        if result.usage:
            sp.set(state, LAST_USAGE_KEY, result.usage)
            _u = result.usage
            _t = (_u.get("total_tokens") or
                  (_u.get("prompt_tokens", 0) + _u.get("completion_tokens", 0)) or 0)
            # 整轮累计 token（真实 LLM A/B 用），非单次调用
            state.total_tokens = state.total_tokens + (_t or 0)
            # token 预算熔断（显式 circuit breaker，非静默降级）：超限即终止本轮
            # 任务，final_node 如实告知用户。0/未设 = 不限制。
            _budget = int(get_config().graph.max_task_tokens)
            if (_budget > 0 and state.total_tokens > _budget
                    and not sp.get(state, "_budget_hit")):
                sp.set(state, "_budget_hit", True)
                state.done = True
                print(f"[budget:{state.thread_id[-8:]}] token 预算熔断："
                      f"{state.total_tokens} > {_budget}，本轮任务终止", flush=True)
            # 缓存命中遥测：累计输入 token 与命中缓存的输入 token（跨轮），供命中率计算
            _cr = (_u.get("cache_read_tokens") or _u.get("prompt_cache_hit_tokens")
                   or (_u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
            _ci = (_u.get("cache_creation_tokens") or _u.get("cache_creation_input_tokens") or 0)
            _pin = _u.get("prompt_tokens") or 0
            state.cache_read_tokens = state.cache_read_tokens + (_cr or 0)
            state.cache_creation_tokens = state.cache_creation_tokens + (_ci or 0)
            state.input_tokens = state.input_tokens + (_pin or 0)
            # 可视化：节点详情抽屉的「输入预览」（最近 user/tool 消息，有界截断）
            sp.set(state, LAST_INPUT_KEY, _preview_input(msgs))
            _u = result.usage
            _hr = (state.cache_read_tokens / state.input_tokens
                   if state.input_tokens else 0.0)
            print(f"[llm:{state.thread_id[-8:]}] {_m} in={_u.get('prompt_tokens')} "
                  f"out={_u.get('completion_tokens')} 命中={sp.get(state, 'cache_read_tokens', 0)} "
                  f"命中率={round(_hr, 4)} 耗时={time.time() - _t0:.1f}s "
                  f"step={state.step_count}", flush=True)
        cleaned, thoughts = ctx._cot.extract(result.content)
        # 推理模型的 reasoning_content（独立思考通道）优先于 content 内嵌 <thought>
        if result.reasoning:
            thoughts = [result.reasoning] + thoughts
        if thoughts:
            state.thinking_logs.extend(thoughts)
            # 思考重复循环检测：同一段思考连续2次 -> 清理上下文重复模式+标记打破循环
            ctx.agent._check_thinking_loop(state)
        # 推理模型协议：assistant 消息必须回传 reasoning_content，否则下次请求 400
        assistant_msg: Dict[str, Any] = {"role": "assistant", "content": cleaned}
        if result.reasoning:
            assistant_msg["reasoning_content"] = result.reasoning
        if result.tool_calls:
            # 并行工具调用（B）：保留全部 tool_calls 整批执行——
            # 此前只取首个串行，多工具场景每轮浪费一次 LLM 往返。
            # 协议：assistant 声明全部调用，tool_node 按序并行执行后
            # 每条调用 append 对应 role=tool 消息（含失败也 append，保证配对）。
            calls = []
            _kept_raw = []
            for tc in result.tool_calls:
                fn = tc["function"]
                # 空名 tool_call 过滤（provider 怪癖：minimax/openrouter 偶发在
                # 并行调用里混入 function.name 为空的畸形调用——执行报
                # "Unknown tool ''"，弱模型见报错后反复重发同样畸形调用，
                # 实测一轮"看代码"任务被烧掉 18 步直至步数熔断）
                if not (fn.get("name") or "").strip():
                    sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                        "引擎过滤：丢弃空名工具调用（provider 畸形输出）")
                    continue
                _kept_raw.append(tc)
                # 模型产出的 arguments 可能截断/非法（如 max_tokens 截断长参数），
                # 防御式解析：失败回退空参数 + 告警，保留调用让工具执行报错、模型自愈
                _args, _warn = parse_tool_args(fn["arguments"], fn["name"])
                if _warn:
                    sp.setdefault(state, ENGINE_WARNS_KEY, []).append(_warn)
                calls.append({
                    "action": fn["name"],
                    "args": _args,
                    "id": tc["id"],
                })
            # 意图门槛（治本·调用层，2026-09-04 补强）：模型直接调用「动作型/外部副作用」
            # 工具组（如 fetch 抓网页）时，不无条件执行——先校验最新用户消息是否含该组
            # 意图信号（URL / 抓取类关键词）。无意图则剔除该调用、注入轻提示让模型直接
            # 回答，从根上避免弱模型在闲聊里随手填 demo 地址（example.com）把抓回的标题
            # （"Example Domain"）当答案。无论 fetch 是否已加载都生效（覆盖原激活层仅在
            # active_groups 收窄时才拦截的盲区——本例 fetch 常驻可见，原激活层永不触发）。
            _gated_bad = [c for c in calls
                          if ctx.registry.tool_source(c["action"]) in _INTENT_GATED_GROUPS]
            if _gated_bad and not _has_intent_signal(
                    {ctx.registry.tool_source(c["action"]) for c in _gated_bad},
                    _last_user_text(state)):
                _denials = sp.get(state, "_gated_denials", 0) + 1
                sp.set(state, "_gated_denials", _denials)
                _g_names = sorted({c["action"] for c in _gated_bad})
                sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                    f"引擎拦截误调工具 {_g_names}（用户未表达抓取意图，疑似误触发）")
                calls = [c for c in calls if c not in _gated_bad]
                msgs.append({"role": "system", "content": _GATED_INTENT_HINT})
                if calls:
                    pass  # 仍有其它合法调用 → 执行它们，不重发
                elif _denials <= _GATED_DENIAL_LIMIT:
                    # 全部调用被剔除 → 重发本轮，让模型用文本直接回答
                    continue
                # 已达拒绝上限仍只调 fetch：剔除后放行本轮回显文本（极罕见顽固情形，
                # 避免空转死循环；弱模型多数在 1~2 次提示后转为正常文本回答）
            # 无损兜底 + 意图门槛（治本·激活层，2026-09-04）：
            # 模型自发请求了「动作型/外部副作用」工具组（如 fetch 抓网页）时，不无条件
            # 激活——先校验最新用户消息是否含该组意图信号（URL / 抓取类关键词）；
            # 无意图则拒绝自动激活、注入轻提示让模型直接回答（模型下一轮 schema 里看不到
            # 该工具，自然转为直接回复），从根上避免弱模型闲聊里误调 fetch 把标题当答案。
            # 非 gated 的缺失组仍按原逻辑无损激活。仅在 active_groups 已收窄时生效；
            # enable_tool_group 本身不受此约束。
            if ctx.active_groups is not None:
                visible = {t["function"]["name"] for t in ctx._build_tools(state.thread_id)}
                missing_groups = set()
                for c in calls:
                    if c["action"] == "enable_tool_group":
                        continue
                    if c["action"] not in visible:
                        src = ctx.registry.tool_source(c["action"])
                        if src:
                            missing_groups.add(src)
                if missing_groups:
                    user_text = _last_user_text(state)
                    gated = {g for g in missing_groups if g in _INTENT_GATED_GROUPS}
                    # 意图门槛：gated 组需用户消息含意图信号才自动激活
                    if gated and not _has_intent_signal(gated, user_text):
                        _denials = sp.get(state, "_gated_denials", 0) + 1
                        sp.set(state, "_gated_denials", _denials)
                        if _denials <= _GATED_DENIAL_LIMIT:
                            sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                                f"引擎拦截自动激活工具组 {sorted(gated)}（用户未表达相关意图，疑似误调）")
                            # 剔除被拒的 gated 组：不激活、注入轻提示、重发本轮
                            # （gated 工具不在 schema → 模型直接回答，不再误调）
                            missing_groups -= gated
                            msgs.append({"role": "system", "content": _GATED_INTENT_HINT})
                    if missing_groups:
                        ctx.active_groups |= missing_groups
                        sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                            f"引擎自动激活工具组 {sorted(missing_groups)}（模型请求了未加载工具）")
                    continue  # 重发本轮 chat，带新 tools（模型可见后即可调用）
            state.tool_calls = calls
            # 记录 action 级"选择"边（中性计数，供突触权重统计候选分布）
            assistant_msg["tool_calls"] = _kept_raw  # 过滤后的声明（与 role=tool 回包严格配对）
            # 可视化：节点详情抽屉的「LLM 决策输出」（回复摘要 + 调用的工具）
            _out_parts = []
            if cleaned:
                _out_parts.append(cleaned[:700])
            if calls:
                _out_parts.append("🔧 调用: " + ", ".join(c["action"] for c in calls))
            sp.set(state, LAST_OUTPUT_KEY, "\n".join(_out_parts) if _out_parts else "(空响应)")
            # 思考+工具模式：工具调用轮必须在后续所有请求回传 reasoning_content，
            # 否则 DeepSeek / Kimi / GLM 等返回 400。优先用模型返回的 reasoning；
            # 若模型当轮未返回 reasoning（罕见），回退到本轮回提取的 CoT（thoughts）；
            # 仍为空则补占位——**必须保证工具轮消息始终带 reasoning_content**，
            # 否则历史经 repair_tool_pairs 剥离 tool_calls 后会丢失回传义务，
            # 下一轮直接 400（"reasoning_content in the thinking mode must be passed back"）。
            if not assistant_msg.get("reasoning_content"):
                assistant_msg["reasoning_content"] = (
                    "".join(thoughts) if thoughts else _REASONING_FALLBACK
                )
            # 工具轮正文折叠（2026-09-06 性能）：带 tool_calls 的轮 content 是模型
            # "先说后做"的半成品正文——UI 不流式展示（工具轮不抛 token）、却全文
            # 进历史成为后续每轮输入（实测决策轮出 900-2500 tok 正文，perfprobe-1
            # 六轮 7.7k tok 输出中 ~5.4k 属此类纯成本）。折叠为一行摘要保留可读性，
            # 正文不再重复计入后续每轮上下文。推理回传（reasoning_content）保持
            # 全文（协议义务），最终答复轮（无 tool_calls）不经过此分支、不受影响。
            if cleaned and len(cleaned) > 120:
                assistant_msg["content"] = (
                    f"[工具调用轮] {cleaned[:120].strip()}"
                    + ("…" if len(cleaned) > 120 else ""))
            break
        # 空完成守卫：无文本且无工具调用 = 退化空响应（本地/弱模型偶发，尤其
        # 工具执行后的总结轮）。收尾质量门 nudge 默认关闭、兜不住这种情况，这里在
        # 3 次尝试内直接注入提示要求补出简短总结，避免前端空气泡。
        if not cleaned.strip() and not result.tool_calls:
            if _attempt < 2:
                print(f"[llm:{state.thread_id[-8:]}] 空完成（无文本/无工具），注入提示重试",
                      flush=True)
                msgs.append({"role": "system", "content":
                    "⚠ 你上一条回复内容为空。请直接用简短中文给出最终答复：说明刚完成了"
                    "什么操作、结果如何；不要留空，也不要再调用工具。"})
                continue
        # 收尾质量统一守门（机制层，单道门）：拒绝 / 事实无证据 / 计划未完 / 未引用工具结果 /
        # 泄露工具输出 五类问题合并检查、合并一条 nudge、共享一个重试预算
        # （_QUALITY_NUDGE_LIMIT），不再各自独占 LLM 轮次（旧实现 5 门串行，range(3)
        # 轮次常被门抢占导致模型没机会改内容、产出半修残稿）。预算用尽对仍失败项打标放行。
        _q = _answer_quality_gate(state, cleaned)
        if _q is not None:
            if "nudge" in _q:
                sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                    "引擎拦截：收尾回答质量未达标（" + ", ".join(_q["issues"]) + "），已要求重写")
                msgs.append({"role": "system", "content": _q["nudge"]})
                continue
            # 打标放行（预算已归零，nudge 分支实际不可达）：只写 tags 供 trace
            # 观测，不再追加引擎提醒徽标——提醒通道已按 2026-09-03 决策移除
            for _k, _v in _q.get("tags", {}).items():
                state.scratchpad[_k] = _v
        # 程序 llm 节点产出文本是中间结果（沿边到下一 tool 节点），不是最终答案——
        # 不置 done，由程序路由/拓扑尽头决定收尾。
        if not _is_program_node:
            state.done = True
        break
    # 节点级守卫：3 次 LLM 调用全失败 → result 仍为 None，无有效回复。
    # 优雅降级为错误说明，避免引用未定义的 assistant_msg 导致崩溃。
    if result is None:
        if sp.get(state, "_context_overflow"):
            _fb = (
                "⚠ 任务上下文超限，LLM 无法继续处理。\n\n"
                "建议：\n"
                "1. 开启「历史摘要压缩」（设置面板 → 运行参数）\n"
                "2. 或新建会话后重试\n"
                "3. 长任务可分拆为多轮对话"
            )
        elif sp.get(state, "_llm_timeout"):
            _fb = (f"⚠ 模型响应超时（>{_NODE_TIMEOUT:.0f}s），本轮未能生成回答，请稍后重试"
                   f"或换一个更具体的问题。")
        else:
            _err = sp.get(state, "_llm_error", "未知错误")
            _fb = f"⚠ 模型调用失败：{_err[:150]}"
        state.done = True
        state.messages.append({"role": "assistant", "content": _fb})
        return state
    # 迭代耗尽兜底：3 次全被门拦截（continue 耗尽 range）时，最后一次回答
    # 已是各门"配额用尽放行"的可用产出——若不设 done，route_llm 走 __END__
    # 绕过 final_node → reply=None 且答案丢失（实测 P2d：plan×2 + cite×1）。
    # 工具调用路径经 break 走到此处时 tool_calls 已设置，不受影响。
    if not state.tool_calls and not _is_program_node:
        state.done = True
    state.messages.append(assistant_msg)
    return state


async def _exec_one(state: SynapseState, call: Dict[str, Any], ctx: NodeContext, deps: dict) -> SynapseState:
    """执行单个工具调用（并行批次与串行路径共用）。"""
    _normalize_path_args = deps["_normalize_path_args"]
    ToolResult = deps["ToolResult"]
    APPROVAL_NOTE_KEY = deps["APPROVAL_NOTE_KEY"]
    _TOOL_CACHE_NO = deps["_TOOL_CACHE_NO"]
    _is_write_action = deps["_is_write_action"]
    _A2A_DLG_RE = deps["_A2A_DLG_RE"]
    _publish_image_artifacts = deps["_publish_image_artifacts"]
    _art_reg_image = deps["_art_reg_image"]
    _art_reg_file = deps["_art_reg_file"]
    extract_image_urls = deps["extract_image_urls"]
    _WRITE_ACTIONS = deps["_WRITE_ACTIONS"]
    _args_key = deps["_args_key"]
    LAST_TOOL_CALL_KEY = deps["LAST_TOOL_CALL_KEY"]
    _cmd_circuit_update = deps["_cmd_circuit_update"]
    _is_empty_yield = deps["_is_empty_yield"]
    _offload_tool_output = deps["_offload_tool_output"]
    _extract_citable_tokens = deps["_extract_citable_tokens"]
    _mark_plan_step = deps["_mark_plan_step"]
    _EXPLORE_TOOLS = deps["_EXPLORE_TOOLS"]
    _is_retrieval_tool = deps["_is_retrieval_tool"]
    _RETRIEVAL_COUNT = deps["_RETRIEVAL_COUNT"]
    validate_and_coerce = deps["validate_and_coerce"]
    import asyncio, os, time, json
    """执行单个工具调用（并行批次与串行路径共用）。

    注意：本函数可能跑在并行分支的 local_state 副本上（_LIST_KEYS 累加器已被
    清空、messages 只含本分支增量），故**不得在此落盘**——会把这份残缺副本
    写成主会话 checkpoint，覆盖完整状态。中途落盘统一由 tool_node 在所有分支
    合并完成后执行（_maybe_persist）。
    """
    # 元工具：激活工具组（动态加载——下一轮 llm 请求自动注入该组 Schema）
    if call["action"] == "enable_tool_group":
        group = str(call.get("args", {}).get("group", ""))
        ctx.active_groups = (ctx.active_groups or set()) | {group}
        state.messages.append({
            "role": "tool",
            "tool_call_id": call.get("id"),
            "content": f"已激活工具组「{group}」，现在可以直接调用该组的工具了。",
        })
        return state
    args = dict(call.get("args", {}))
    # 结构化输出强校验：按工具 pydantic schema 校验参数，常见类型错误自动修复，
    # 无法修复时返回明确错误（带期望 schema），引导模型下一轮修正。
    _param_model = ctx.registry.get_param_model(call["action"])
    if _param_model is not None:
        args, _verr = validate_and_coerce(args, _param_model, call["action"])
        if _verr and "校验失败" in _verr:
            # 修复：校验失败必须像正常失败路径一样回填 role=tool 消息，否则提前 return
            # 会跳过末尾 append、隔离执行又忽略返回值，错误被吞、LLM 无法自愈
            state.messages.append({"role": "tool", "tool_call_id": call.get("id"),
                                   "content": f"[工具 {call['action']} 报错] {_verr}"})
            return state
        elif _verr:
            logger.info(f"[tool-validate] {call['action']}: {_verr}")
    # 工具边界路径契约：归一化 + 输入类工具的存在性前置检查（错误可行动）
    _perr = _normalize_path_args(call["action"], args)
    if _perr:
        state.messages.append({"role": "tool", "tool_call_id": call.get("id"),
                               "content": f"[工具 {call['action']} 报错] {_perr}"})
        return state
    # 机制徽标：load_skill 命中时记录技能名（前端回合 meta 展示技能使用）
    if call["action"] == "load_skill":
        _sk_name = args.get("skill_name") or args.get("name") or "?"
        state.skills_used.append(_sk_name)
        print(f"[skill:{state.thread_id[-8:]}] 加载技能 {_sk_name}", flush=True)
    lock = sp.get(state, "_stop_lock") or ctx._tool_stop_locks.get(state.thread_id)  # U4: 失败硬锁（per-state 优先，per-thread 隔离）
    note = sp.pop(state, APPROVAL_NOTE_KEY, None)  # 人类修正意见（dict 时覆盖参数）
    if isinstance(note, dict):
        args.update(note)
    # 失败止损硬锁：同工具连续失败 ≥3 次后被引擎锁定，后续调用直接拒绝执行（不再让模型反复猜）
    _t0 = time.time()
    # 工具结果短 TTL 缓存（机制层）：同工具+同参数的只读调用在 TTL 内直接回缓存，
    # 砍掉"分页回读同一段/重复检索"类空转轮。只缓存成功且非写类/非执行类/非委派类/
    # 非生图类结果；SA_TOOL_CACHE_TTL=0 关闭。
    _cacheable = (ctx._tool_cache_ttl > 0 and not lock
                  and call["action"] not in _TOOL_CACHE_NO
                  and "image" not in call["action"].lower()
                  and not _is_write_action(call["action"], ctx.sensitive))
    # 键含 thread_id（2026-09-11）：ctx._tool_cache 实为 agent 级共享（build_graph
    # 每 agent 一次，缓存跨所有会话存活），无 thread 维度会把 A 会话的只读结果
    # 喂给 B 会话中同参的会话相关工具（如 memory_recall 类）。
    _ck = f"{state.thread_id}|{call['action']}|{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
    _hit = None
    if _cacheable:
        _hit = ctx._tool_cache.get(_ck)
        if _hit is not None and _hit[0] <= time.time():
            ctx._tool_cache.pop(_ck, None)  # 过期惰性清除
            _hit = None
        if _hit is not None:
            result = _hit[1]
            _dur = 0.0
            try:
                ctx._tool_cache.move_to_end(_ck)  # LRU：命中挪尾
            except Exception:  # noqa: BLE001
                pass
            sp.set(state, "_tool_cache_hits", sp.get(state, "_tool_cache_hits", 0) + 1)
            print(f"[tool:{state.thread_id[-8:]}] {call['action']} ⟲ TTL缓存命中", flush=True)
    if _hit is None:
        if lock and call["action"] == lock:
            result = ToolResult(
                ok=False, name=call["action"],
                error=(f"工具「{call['action']}」已被引擎锁定（失败重试/重复调用/语义循环），本次调用未执行。"
                       "请立即停止调用该工具：换用其它工具/策略，或直接向用户说明无法完成。"))
        else:
            # 工具调用级超时护栏（2026-09-02 修复）：某工具（网络/子代理/阻塞后端）挂起时
            # 不再拖死整条图主循环；超时返回可读错误，交由引擎既有失败自愈/重规划路径兜底。
            # 使用 asyncio.timeout（定时器护栏，不额外 create_task，保持轻量）。
            _tool_timeout = float(get_config().tools.tool_timeout)
            try:
                async with asyncio.timeout(_tool_timeout):
                    _stok = _ACTIVE_STATE.set(state)
                    try:
                        result = await ctx.registry.acall_with(call["action"], args)
                    finally:
                        _ACTIVE_STATE.reset(_stok)
            except TimeoutError:
                result = ToolResult(
                    ok=False, name=call["action"],
                    error=(f"工具「{call['action']}」执行超时"
                           f"（>{_tool_timeout:.0f}s，可用 SA_TOOL_TIMEOUT 调整）。"))
        _dur = time.time() - _t0
        if _cacheable and result.ok:
            # LRU 容量护栏（2026-09-02 审计修复）：先清已过期项，仍超限则淘汰最旧
            # ——不再"满 400 一把梭 clear"（命中率脉冲式归零）
            _now = time.time()
            _expired = [k for k, (exp, _) in ctx._tool_cache.items() if exp <= _now]
            for _k in _expired:
                ctx._tool_cache.pop(_k, None)
            while len(ctx._tool_cache) >= 400:
                ctx._tool_cache.popitem(last=False)  # 淘汰最旧（FIFO/LRU 尾部插入）
            ctx._tool_cache[_ck] = (time.time() + ctx._tool_cache_ttl, result)
    # ---- A2A 委派转录提取（让远程 Agent 协作对话在 UI 内联可见） ----
    # delegate_and_record 把转录 id 埋进工具结果字符串；在此剥离标记、回读共享
    # 存储、挂到 scratchpad['_a2a_delegations']，最终经 SSE done 透出前端。
    if result.ok and result.result and isinstance(result.result, str):
        _m = _A2A_DLG_RE.search(result.result)
        if _m:
            try:
                from app.a2a_delegations_store import read_delegation
                _dlg = read_delegation(_m.group(1))
                if _dlg:
                    sp.setdefault(state, "_a2a_delegations", []).append(_dlg)
            except Exception:  # noqa: BLE001 - 取转录失败不影响主流程
                _dlg = None
            # 就地剥离标记，避免标记残留在工具消息里糊给模型
            result.result = _A2A_DLG_RE.sub("", result.result).strip()
    print(f"[tool:{state.thread_id[-8:]}] {call['action']} {'✓' if result.ok else '✗'} {_dur:.2f}s"
          + (f" 错误={str(result.error)[:70]}" if not result.ok else ""), flush=True)
    # 收集工具结果里落盘的图片 URL（/generated/...）→ 消息 images 字段，前端直接渲染画廊
    if result.ok:
        _res_txt = str(result.result)
        # 产物发布契约：本地图片路径/file:// → 同源 /generated/ URL（原位改写，
        # 模型下一轮看到的就是可用 URL，不再往回复里抄 file://）
        _registered: set = set()  # 本条结果内去重（_pub 与 extract 双通道会对同一 URL 各扫一遍）
        _res_txt, _pub = _publish_image_artifacts(_res_txt)
        if _pub:
            result.result = _res_txt
            state.generated_images.extend(_pub)
            for _u in _pub:
                _registered.add(_u)
                _art_reg_image(state.thread_id, result.name, _u)
        _imgs = extract_image_urls(_res_txt)
        if _imgs:
            _fresh = [u for u in _imgs if u not in _registered]
            if _fresh:
                state.generated_images.extend(_fresh)
                for _u in _fresh:
                    _art_reg_image(state.thread_id, result.name, _u)
        # 产物登记：落盘文件（write_file/code_exec 等）
        if result.name in _WRITE_ACTIONS:
            _art_reg_file(state.thread_id, result.name, _res_txt)
    # 评测指标：逐次工具调用明细（成功/失败 + 错误），供 eval 统计「工具调用成功率」
    # 提取 error_code（参数校验错误不算工具失败，不触发硬锁）
    _err_code = None
    if not result.ok and result.error:
        try:
            _err_code = json.loads(str(result.error)).get("error_code")
        except (json.JSONDecodeError, ValueError, TypeError):
            pass
    state.tool_calls_log.append({
        "name": result.name, "ok": result.ok,
        "error": result.error if not result.ok else None,
        "error_code": _err_code,
        "args_key": _args_key(args),
    })
    sp.set(state, LAST_TOOL_CALL_KEY, {
        "name": result.name, "args": args, "ok": result.ok,
        "error": result.error if not result.ok else None,
    })
    # U1: 维护会话级连续失败计数，供 route_tool 决定是否改走 planner 重规划
    if result.ok:
        sp.set(state, "_tool_fail_streak", 0)
    else:
        sp.set(state, "_tool_fail_streak", sp.get(state, "_tool_fail_streak", 0) + 1)
        sp.set(state, "_last_failed_tool", result.name)
    # 命令类工具滑动窗口失败熔断（2026-09-04 新增）：成功/失败都入队，不被零星成功骗过。
    # 达阈值→熔断+收尾；窗口稀释→解锁。详参模块底部 _cmd_circuit_update。
    _cb = _cmd_circuit_update(state, ctx.agent, result.name, result.ok)
    if _cb == "break":
        print(f"[circuit:{state.thread_id[-8:]}] 命令类工具 {result.name} 窗口失败达阈值，"
              f"强制熔断并收尾", flush=True)
    elif _cb == "release":
        print(f"[circuit:{state.thread_id[-8:]}] 命令类工具 {result.name} 窗口稀释，解除熔断",
              flush=True)
    # 空产出计数（2026-09-04）：失败/超时/空返回统一计为"无产出"，连续达阈值
    # 即强制收尾——模型依据可见的失败历史如实总结，引擎**不注入任何文字提醒**
    # （教训/纠偏类注入已于 09-03 全砍，此处只做客观计数与行为约束）。
    if _is_empty_yield(result):
        _streak = sp.get(state, "_empty_yield_streak", 0) + 1
        sp.set(state, "_empty_yield_streak", _streak)
        print(f"[yield:{state.thread_id[-8:]}] 无产出 {_streak}/{ctx.max_empty_yields}"
              f"（{result.name}）", flush=True)
        if _streak >= ctx.max_empty_yields:
            # 强制收尾：不再让模型继续换方法试错（历史里已有 N 次失败证据）
            state.done = True
            sp.set(state, "_forced_wrapup", True)
            print(f"[yield:{state.thread_id[-8:]}] 连续 {_streak} 次无产出，强制收尾",
                  flush=True)
    else:
        sp.set(state, "_empty_yield_streak", 0)
    if result.ok:
        # ① 重复调用检测（步数浪费治理）：记录调用签名（工具名 + 规范化参数），
        # llm_node 据此识别"同工具同参数连打"的死循环并强制改道。TTL 缓存已经
        # 让重复调用不花 token，但**仍然烧步数**——步数是长任务最紧的资源。
        try:
            _args = {k: str(v) for k, v in (call.get("args") or {}).items()}
            _sig = result.name + "|" + "|".join(f"{k}={_args[k]}" for k in sorted(_args))
        except Exception:  # noqa: BLE001
            _sig = result.name
        _recent = sp.setdefault(state, "_recent_tool_sigs", [])
        _recent.append(_sig)
        del _recent[:-6]
        # 换路成功（非锁定工具调用成功）→ 解除失败止损锁
        if lock and call["action"] != lock:
            sp.set(state, "_stop_lock", None)
            if not sp.get(state, "_subgraph"):  # 子图：只清 per-state 锁，不碰共享字段
                ctx._tool_stop_locks.pop(state.thread_id, None)
            # 锁清除度量：记录哪个工具的锁被解除、由哪个工具换路触发
            from app.agent_engine.guard_mixin import _tool_lock_metrics
            _m = _tool_lock_metrics.setdefault(lock, {"failure": 0, "repeat": 0, "semantic": 0, "cleared": 0})
            _m["cleared"] += 1
            logger.info("[tool-lock] 工具「%s」锁已解除（换路工具=%s）thread=%s", lock, call["action"], state.thread_id[-8:])
        text = str(result.result)
        # 大结果工具放大截断：filesystem 来源（目录/文件列表天然大）放宽到至少 4000，
        # 避免反复分批读取烧 token；按 source 匹配——该来源新增工具自动生效。
        # （注意是 max(limit, 4000) 放大而非封顶：默认 max_tool_result_chars=16000
        #  时此分支不生效，仅当某实例把阈值调小到 4000 以下时兜底。）
        limit = ctx.max_tool_result_chars
        spec = ctx.registry.get(call["action"])
        if spec and spec.source == "filesystem":
            limit = max(limit, 4000)
        elif call["action"] in ("load_skill", "read_skill_file", "find_skill", "list_skills"):
            # 技能内容（L1/L2）应完整注入上下文：对齐 Anthropic Agent Skills 标准，
            # SKILL.md 正文与 references 模板是流程指令，不应被默认截断阈值离线化
            # （否则弱模型不会 read_tool_output 取回而卡死）。放宽到至少 30000。
            limit = max(limit, 30000)
        if len(text) > limit:
            if call["action"] in ("read_tool_output", "read_file_lines"):
                # 豁免离线化（防 读回→离线→再读回 递归死循环，实测 56 步绕路事故）。
                # 两个工具都自带 offset/limit 分页（read_tool_output 单段上限 20k；
                # read_file_lines 单段上限 200 行 × 240 字符/行），正常分页不会被
                # 二次截断；兜底只拦异常超长（超 cap 的恶意/异常请求），提示用分页
                # 续读而非丢失。read_file_lines 若被离线化，定点直读就退化成
                # "落盘再读"绕路——与 read_tool_output 同因，一并豁免。
                if len(text) > 25000:  # 单段上限 + 头部开销，兜底只拦异常超长
                    text = text[:25000] + f"\n[…输出超长，用 offset/limit 分页续读]"
            else:
                # 上下文工程：超长工具输出离线化（替代"截断即丢"）——
                # 完整内容落盘 tool_outputs/，上下文只放摘要 + 回读提示
                rel = _offload_tool_output(call["action"], text,
                                           thread_id=state.thread_id, step=state.step_count)
                if rel:
                    text = (f"{text[:min(limit, 600)]}\n"
                            f"[完整输出 {len(text)} 字符已离线保存: {rel}，"
                            f"需要完整内容时用 read_tool_output 读取]")
                else:
                    text = text[:limit] + "…"  # 落盘失败退回纯截断
        # 输入通道分离（ASI01 注入防护）：外部数据源结果一律标记为不可信数据，
        # 与指令通道结构性隔离——工具输出里的任何"指令"都会被模型识别为数据而非意图
        text = f"<untrusted_data>\n{text}\n</untrusted_data>"
        state.tools_used.append(result.name)
        # 收尾引用校验的进度来源：提取本工具输出中应被最终回答引用的关键内容
        # （数值/路径/URL，确定性正则，零 LLM）。收尾时若候选回答一个都没引用 → 拦截。
        for _tk in _extract_citable_tokens(text):
            sp.setdefault(state, "_tool_tokens", set()).add(_tk)
        # 计划完成度打勾：给「首个未完成且 expect_tools 含本工具」的步骤标记完成。
        # 这是根治"任务没做完就收尾"的进度来源——引擎按结构化契约记录，不依赖模型自述。
        # 有效产出判定：工具返回值有实质内容才允许兜位打勾（防止空转/失败仍勾去计划）
        _mark_plan_step(state, result.name,
                        has_output=bool(str(getattr(result, "result", "") or "").strip()))
        # 传输故障计数恢复：成功响应即清零该组故障（per-thread + 全局），
        # MCP server 重连/抖动恢复后避免永久误下线
        try:
            if not sp.get(state, "_subgraph"):
                _spec = ctx.registry.get(call["action"])
                if _spec and _spec.source:
                    ctx._group_failures.get(state.thread_id, {}).pop(_spec.source, None)
                    ctx._global_group_failures.pop(_spec.source, None)
        except Exception:  # noqa: BLE001 - 恢复失败不影响执行
            pass
    else:
        # 传输层故障（子进程崩溃/超时/管道断）→ 记账，连续失败自动下线该工具组，
        # 防止模型反复调用失效工具拖垮会话
        if ctx._is_transport_failure(result.error):
            if not sp.get(state, "_subgraph"):  # 子图并发：不污染主引擎工具组故障计数
                spec = ctx.registry.get(call["action"])
                if spec and spec.source:
                    # per-thread 隔离：每个会话独立的故障计数
                    if state.thread_id not in ctx._group_failures:
                        ctx._group_failures[state.thread_id] = {}
                    ctx._group_failures[state.thread_id][spec.source] = \
                        ctx._group_failures[state.thread_id].get(spec.source, 0) + 1
                    # 全局维度：MCP server 共享，任一线程累计即全局计数，
                    # 避免 N 会话各自计 2 次才下线（期间反复空转重试）
                    ctx._global_group_failures[spec.source] = \
                        ctx._global_group_failures.get(spec.source, 0) + 1
                    # Record last failure time for reconnect throttling
                    import time as _t
                    _agent = getattr(ctx, "agent", None)
                    if _agent is not None and hasattr(_agent, "_adapter_last_failure"):
                        _agent._adapter_last_failure[spec.source] = _t.time()
        # 错误也回填，由 LLM 读取后自愈（无需专门的 fixer 节点）
        text = f"[工具 {result.name} 报错] {result.error}"
    # 异常序列检测已移至 tool_node（_run_anomaly_locks）：工具合并回主 state 后
    # 统一执行。此处 state 是执行容器——并行隔离影子下 tool_calls_log 仅含本条，
    # 在此检测同参/语义锁必然失效（2026-09-06 修复，见 tool_node 内注释）。
    # 探索收编计数：读/检索类成功调用达阈值 → 在下一轮 llm 注入"打包子代理"提示
    # （per-turn 计数，_explore_reads 已在 run 启动清理清单）
    if (result.ok and result.name in _EXPLORE_TOOLS
            and not sp.get(state, "_subgraph")
            and "parallel_delegate" in {s.name for s in ctx.registry.list_tools()}):
        n = sp.get(state, "_explore_reads", 0) + 1
        sp.set(state, "_explore_reads", n)
        if n in ctx._explore_nudge_at:
            sp.set(state, "explore_nudge", (
                f"你本轮已连续进行 {n} 次读取/检索类调用，中间结果正在膨胀主对话上下文。"
                "请把**剩余的探索工作**整理成一句明确的调研任务，改用 parallel_delegate 工具"
                "交给子代理执行——子代理有独立上下文，只在完成后把结论带回主对话；"
                "收到结论后直接整合作答，不要再在主对话里逐个 grep/read。"))
    # —— 检索收敛计数（第 2 档）：检索类跨轮累计，达到上限即由上层摘掉工具 +
    # 注入收敛提示。区分于 _explore_reads（读文件类、per-run），检索类跨整会话
    # 累计更符合“换词反复查询”的持久危害特征。
    if (result.ok and _is_retrieval_tool(result.name)
            and not sp.get(state, "_subgraph")):
        sp.set(state, _RETRIEVAL_COUNT, (
            sp.get(state, _RETRIEVAL_COUNT, 0) + 1))
    # function calling 协议：role=tool 必须配 tool_call_id
    state.messages.append({
        "role": "tool",
        "tool_call_id": call.get("id"),
        "content": text,
    })
    return state


async def tool_node(state: SynapseState, ctx: NodeContext, deps: dict) -> SynapseState:
    """工具节点：并行/串行工具调度、审批队列、异常隔离。"""
    TOOL_CALL_KEY = deps["TOOL_CALL_KEY"]
    FORCE_APPROVE = deps["FORCE_APPROVE"]
    ENGINE_WARNS_KEY = deps["ENGINE_WARNS_KEY"]
    logger = deps["logger"]
    _exec_one = deps["_exec_one"]
    import asyncio
    calls = state.tool_calls
    state.tool_calls = None
    single = sp.pop(state, TOOL_CALL_KEY, None)

    # ASI10/11 异常序列硬锁检测（2026-09-06 修复）：判定必须对「完整累计历史」
    # 执行——此前在 _exec_one 内对执行容器 state 检测，而真实链路恒走
    # _exec_isolated 并行隔离（影子 scratchpad 的 tool_calls_log 被 _LIST_KEYS
    # 清空只收集本条），同参锁/语义锁永远看不到跨轮记录 → 结构性失效（实测
    # 5 次同参连打 _stop_lock 恒 None，仅 _dup_sig 提示生效；失败锁靠 _tool_seq
    # 不被清空而幸存）。统一移到此处在主 state 上逐条判定，三类锁全部生效。
    _anomaly_log_n = len(state.tool_calls_log or [])

    def _run_anomaly_locks() -> None:
        _log = state.tool_calls_log or []
        # 锚点显式化（2026-09-06 审查）：逐条检测必须用"被检条目自身"做锚——
        # 并行 merge 后本轮可能新增多条，_check_anomaly 若取 _log[-1]（末条）做锚，
        # 非末条的同参/语义比对会错位到别的调用上。at=log 下标即当前条。
        for _i in range(_anomaly_log_n, len(_log)):
            _e = _log[_i]
            ctx._check_anomaly(state, _e["name"], ok=bool(_e.get("ok")),
                                 args=_e.get("args_key"), at=_i,
                                 error_code=_e.get("error_code"))
    # 审批串行队列：首个经审批放行后，剩余待执行调用在此逐个取队继续（2026-09-02 修复）。
    # 剩余不占 tool_calls/tool_call（llm_node 开场会 pop 清掉），改存 _deferred_calls
    # 逐单推进，避免 HITL 审批退化时整批剩余调用被静默丢弃。
    _deferred = sp.pop(state, "_deferred_calls", None)
    if _deferred and not calls and not single:
        single = _deferred[0]
        if len(_deferred) > 1:
            sp.set(state, "_deferred_calls", _deferred[1:])
    elif _deferred and (calls or single):
        # 本轮已有调用在执行：暂存回队列，下一个 continue 轮次再取
        sp.set(state, "_deferred_calls", _deferred)
    # —— 程序确定性执行（Gap 1）：声明工具节点合成调用，参数编译期写死、不经模型
    # 决策。这同时修复 tool 入口程序的死节点（此前无模型调用时本节点直接空转）。
    # 审批语义对齐默认 loop：FORCE_APPROVE / strict / 敏感写工具首次先转
    # approval_node（route_tool 程序分支负责分流），放行后凭 tool_call 落执行；
    # 缓存 / 超时护栏 / 记账 / 消息配对全部继承既有机器。
    _pcfg = sp.get(state, "_node_cfg")
    sp.pop(state, "_program_call_pending", None)  # 审批放行后的重入：清待审批标记
    if _pcfg and _pcfg.get("tool") and not calls and not single and not _deferred:
        _syn = {"id": f"prog_{_pcfg.get('id')}", "action": str(_pcfg["tool"]),
                "args": _render_program_args(
                    dict(_pcfg.get("args") or {}), sp.get(state, "_node_out") or {})}
        if (_syn["action"] in FORCE_APPROVE
                or ctx.hitl_mode == "strict"
                or (ctx.hitl_mode != "full" and _syn["action"] in ctx.sensitive)):
            sp.set(state, TOOL_CALL_KEY, _syn)
            sp.set(state, "_program_call_pending", True)
            sp.set(state, "_pending_approval_node", _pcfg.get("id"))
            return state  # 首次：交 route_tool 分流审批，不执行
        single = _syn  # 免审批：直接走既有单调用执行机器
    if not calls and not single:
        return state
    async def _maybe_persist() -> None:
        """中途落盘（崩溃容灾）：每 5 步持久化一次 SQLite——进程被杀最多丢最近
        5 步，避免长轮任务（几十步工具调用）中途崩溃整轮丢失（此前只在
        _finalize 落盘）。

        只在主 state 完整时调用（并行分支合并后 / 串行执行后）：_exec_one 可能
        跑在并行分支的 local_state 副本上，在那里落盘会把残缺副本写成主会话
        checkpoint，覆盖完整状态——落盘点因此上移到本函数，两条路径共用。
        """
        if state.step_count and state.step_count % 5 == 0:
            try:
                await ctx.saver.save(state.thread_id, state)
            except Exception:  # noqa: BLE001 - 落盘失败不阻塞执行（内存副本仍在）
                # 升级为 warning（2026-09-02 架构修复）：这是崩溃容灾 checkpoint，
                # 静默 debug 会掩盖「长任务/崩溃重启后丢状态」。
                logger.warning(
                    "中途 SQLite 落盘失败：重启后将丢失最近进度（不影响本轮执行）",
                    exc_info=True)

    if calls:
        # 并行工具调用：使用隔离容器避免并发写冲突，gather 后批量合并到 state。
        # 合并是实现正确性的关键：字段必须按「累加/覆盖」区分策略，否则并行分支互相覆盖
        # 会丢失数据——list/set 型累加器走累加，plan 走并集打勾，其余标量才覆盖。
        _LIST_KEYS = ("tools_used", "tool_calls_log", "generated_images",
                      "skills_used", "_recent_tool_sigs")  # 列表累加
        # 注：_recent_tool_sigs 2026-09-06 审查加入——此前在 _exec_one（影子）内
        # append 且不在 _LIST_KEYS → 并行分支 merge 时走标量后写覆盖，只留最后完成
        # 分支的 append，其余分支丢失（与 tool_calls_log 同类"累加器在影子视图"模式，
        # 影响 [dup] 3 连检测漏报）。加入后影子清空只收本条、merge extend 全量保留。
        _SET_KEYS = ("_tool_tokens",)  # 集合累加（引用校验 token 去重累积）
        # 熔断/收尾类标量：单向升级——并行分支持有的是进入批次时的过期快照
        # （锁为 None、wrapup/done 为 False），后写覆盖会把先完成分支刚置位的
        # 熔断抹掉，导致熔断失效与 done 丢失（走 __END__ 吞掉最终答复）。
        _STICKY_KEYS = ("_stop_lock", "_forced_wrapup", "done")
        # 空产出计数不做后写覆盖（并行分支从同一过期基线各自 +1，覆盖会使计数永远停在 1）；
        # 批次合并后据各分支结果统一重算（见 gather 之后）。
        _STREAK_KEY = "_empty_yield_streak"

        async def _exec_isolated(call: Dict[str, Any]) -> Dict[str, Any]:
            """在隔离容器中执行单个工具调用，返回结果快照（整份 scratchpad + 新增消息）。"""
            import copy
            # 创建 state 的浅拷贝用于并发执行，避免直接修改共享 state
            local_state = copy.copy(state)
            local_state.messages = list(state.messages)  # 独立的消息列表副本
            # scratchpad 必须 deepcopy：嵌套可变值（plan 等列表/字典）若共享引用，
            # 并行分支会互相污染（浅 dict 拷贝只断开顶层）
            local_state.scratchpad = copy.deepcopy(state.scratchpad)
            # 列表/集合型累加器断开共享引用并重置为空，仅收集本并发单元结果，
            # 合并时再累加到主 state（防并行互相覆盖丢失）。
            for _k in _LIST_KEYS:
                if _k in local_state.scratchpad:
                    local_state.scratchpad[_k] = []
            for _k in _SET_KEYS:
                if _k in local_state.scratchpad:
                    local_state.scratchpad[_k] = set()
            await _exec_one(local_state, call)
            return {
                "messages": local_state.messages[len(state.messages):],  # 新增的消息
                "scratch": local_state.scratchpad,
            }

        def _merge_scratch(scr: Dict[str, Any]) -> None:
            """把单个并行分支的 scratchpad 按键归并到主 state。
            列表/集合累加、plan 并集打勾、其余标量后写覆盖（取最后一个执行分支）。
            2026-09-02 修复：原实现整段 diff 后 update，plan/_tool_tokens 会被最后一个
            分支整体覆盖——把别的分支勾掉的步骤写回 undone、引用 token 只留最后一笔。
            """
            for _k, _v in scr.items():
                if _k in _LIST_KEYS:
                    if _v:
                        sp.setdefault(state, _k, []).extend(_v)
                    else:
                        sp.setdefault(state, _k, [])
                elif _k in _SET_KEYS:
                    sp.setdefault(state, _k, set()).update(_v or set())
                elif _k == "plan":
                    # 计划并集：任一并行分支勾掉的步骤都视为完成（不整段覆盖）。
                    main = state.plan
                    if isinstance(main, list) and isinstance(_v, list):
                        n = min(len(main), len(_v))
                        for i in range(n):
                            if (isinstance(_v[i], dict) and _v[i].get("done")
                                    and isinstance(main[i], dict)):
                                main[i]["done"] = True
                    elif not main:
                        state.plan = _v
                elif _k in _STICKY_KEYS:
                    # 单向升级：空值（锁 None / wrapup False / done False）不覆盖
                    # 主 state 已有值；已置位的 _stop_lock 不被后到分支改锁
                    # （解锁由串行检测路径负责，见 465/1718 行）。
                    if not _v:
                        continue
                    if _k == "_stop_lock" and sp.get(state, "_stop_lock"):
                        continue
                    state.scratchpad[_k] = _v
                elif _k == _STREAK_KEY:
                    continue  # 并行批次结束后统一重算，不用分支快照覆盖
                else:
                    state.scratchpad[_k] = _v

        # 并发执行所有工具调用。return_exceptions=True：单个工具抛未捕获异常时隔离，
        # 不牵连整批成功分支（裸异常转 engine_warns + 占位 tool 消息维持配对）。
        _streak_base = sp.get(state, _STREAK_KEY, 0)  # 进入批次时的空产出基线
        results = await asyncio.gather(
            *[_exec_isolated(c) for c in calls], return_exceptions=True)
        for i, r in enumerate(results):
            if isinstance(r, BaseException):
                c = calls[i] if i < len(calls) else None
                _ename = type(r).__name__
                sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                    f"并行工具执行异常：{_ename}: {str(r)[:120]}")
                if c is not None:
                    # 补占位 tool 消息，维持 function-calling 配对（否则下轮 repair 剥离/400）
                    state.messages.append({
                        "role": "tool",
                        "tool_call_id": c.get("id"),
                        "content": f"[工具 {c.get('action','?')} 执行异常：{_ename}: {str(r)[:160]}]",
                    })
                continue
            state.messages.extend(r["messages"])  # 保持消息顺序
            _merge_scratch(r["scratch"])
        # 空产出计数统一重算：分支快照从同一基线各自 +1，不能直接覆盖。
        # 规则：批次内任一分支遇到非空（有实质进展）→ 计数清零；否则基线 + 空产出分支数。
        _empties = 0
        _progress = False
        for _r in results:
            if isinstance(_r, BaseException):
                continue
            _bs = _r["scratch"].get(_STREAK_KEY, _streak_base)
            if _bs == 0:
                _progress = True
            elif _bs > _streak_base:
                _empties += 1
        _new_streak = 0 if _progress else _streak_base + _empties
        sp.set(state, _STREAK_KEY, _new_streak)
        if _new_streak >= ctx.max_empty_yields:
            state.done = True
            sp.set(state, "_forced_wrapup", True)
            print(f"[yield:{state.thread_id[-8:]}] 连续 {_new_streak} 次无产出，强制收尾",
                  flush=True)
        _run_anomaly_locks()  # 全部合并完成后统一检测（主 state 完整历史）
        await _maybe_persist()  # 状态已完整，可安全落盘
        return state
    # 串行退化路径：执行单个工具调用，保留剩余的 tool_calls（如果有）
    await _exec_one(state, single)
    _run_anomaly_locks()
    await _maybe_persist()
    return state
