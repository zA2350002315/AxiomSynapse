"""graph_runtime/nodes/planner.py — 规划节点与程序参数渲染。"""
from __future__ import annotations

import asyncio
import logging

from synapse_agent import SynapseState
from app.graph_runtime.context import NodeContext
from app.services.state_schema import sp
from app.config import get_config
from synapse_agent.keys import NODE_DETAIL_KEY

logger = logging.getLogger("synapse_agent.graph_runtime.nodes")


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

    if ctx.scene_hint == "dialogue" or sp.get(state, "_chat_only"):
        logger.info(f"[planner:{state.thread_id[-8:]}] 对话模式，跳过规划")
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

        _plan_tool_names = [
            (t.get("function") or {}).get("name") or ""
            for t in (ctx._build_tools(state.thread_id) or [])
        ]
        _pmsgs.append({"role": "system", "content": build_system_prompt(
            ctx._active_model(), _date.today(), tool_names=_plan_tool_names)})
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
            logger.info(f"[planner:{state.thread_id[-8:]}] 规划 LLM 超时，跳过规划")
            sp.set(state, "_planner_timeout", True)
            return state
        sp.set(state, LAST_MODEL_KEY, ctx._active_model())
        if getattr(r, "usage", None):
            sp.set(state, LAST_USAGE_KEY, r.usage)
            _u = r.usage
            _cr = (_u.get("cache_read_tokens") or _u.get("prompt_cache_hit_tokens")
                   or (_u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
            logger.info(f"[planner:{state.thread_id[-8:]}] in={_u.get('prompt_tokens')} "
                  f"out={_u.get('completion_tokens')} 命中={_cr} "
                  f"单次命中率={round(100 * (_cr or 0) / max(1, (_u.get('prompt_tokens') or 1)), 1)}%")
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
                if state.max_steps > 0 and _need > state.max_steps:
                    logger.info(f"[budget:{state.thread_id[-8:]}] 步数预算自适应 "
                          f"{state.max_steps} → {_need}（计划 {len(steps)} 步 × {_factor:g}）")
                    state.max_steps = _need
            except Exception as e:
                    logger.warning("操作失败: %s", e)
            state.plan_origin = next(
                (m.get("content", "") for m in reversed(state.messages)
                 if m.get("role") == "user"), "")
        logger.info(f"[planner:{state.thread_id[-8:]}] needed={bool(steps)} 步骤={len(steps)}")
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
        logger.info(f"[planner:{state.thread_id[-8:]}] ⚠ 规划降级: {type(exc).__name__}: {exc}")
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
