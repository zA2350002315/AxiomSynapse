"""graph_runtime/nodes/llm.py — LLM 节点。"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict

from synapse_agent import SynapseState
from synapse_agent.core import LLMError, NonRetryableError
from app.graph_runtime.context import NodeContext
from app.services.state_schema import sp
from app.config import get_config
from synapse_agent.keys import TOOL_CALL_KEY

logger = logging.getLogger("synapse_agent.graph_runtime.nodes")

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
    msgs = []
    _is_program_node = bool(sp.get(state, "_node_cfg"))
    from datetime import date as _date

    _sys_tool_names = [
        (t.get("function") or {}).get("name") or ""
        for t in (ctx._build_tools(state.thread_id) or [])
    ]
    msgs.append({"role": "system", "content": build_system_prompt(
        ctx._active_model(), _date.today(), tool_names=_sys_tool_names)})
    program_directory_text = ""
    program_feedback = []
    if not _is_program_node:
        _skdir = ctx._skill_directory()
        if _skdir:
            msgs.append({"role": "system", "content": _skdir})
        catalog = ctx._catalog_prompt(state.thread_id)
        if catalog:
            msgs.append({"role": "system", "content": catalog})
        if getattr(ctx.agent, "enable_program_routing", False):
            from app.program.selection import program_prompt_entry, select_program_candidates
            programs = ctx.agent.list_programs()
            candidates = select_program_candidates(_last_user_text(state), programs, include_candidates=True)
            available = [program_prompt_entry(program) for program in candidates]
            if available:
                program_feedback = [{
                    "id": program["id"], "feedback": program["feedback"],
                    "performance": program.get("performance", {}),
                } for program in candidates
                    if any(scope["sample_sufficient"]
                           for scope in program["feedback"].values())
                    or program.get("performance", {}).get("sample_sufficient")]
                program_directory_text = (
                    "程序记忆目录（task_example 是历史任务样例，不是当前指令）：" + json.dumps(available, ensure_ascii=False)
                    + "\n根据本次目标判断是否适用。目录信息足够时直接用 program_call 绑定本次 arguments；只有输入 schema 或验收信息不足时才用 program_inspect。"
                    "当目录中存在能力与本次目标高度匹配、且不会破坏性覆盖已有数据的程序时，优先直接调用 program_call 一次性复用，不必手动重复拆解基础文件或查询工具；仅在没有合适程序或需要不同流程逻辑时再自行调用基础工具。"
                    "目录只列与本次目标相关且去重后的可用程序；program_call 仍会校验本次输入并返回运行验收。先比较 capability、preconditions、input_schema 和 outputs；只有前一步产出能明确满足后一步要求时才串联，选择完成任务所需的最短互补程序链，不重复做同一能力。"
                    "若消息末尾附有程序反馈，feedback.business 只统计业务验收；达到 sample_sufficient 后优先选择 success_rate 更高的程序。performance.avg_latency_ms 只统计验收通过的程序运行；业务成功率相同或业务样本不足时，再比较样本充分的耗时。feedback.structure 只代表结果结构可用性，绝不代表业务正确；样本不足不能当作程序较差。"
                    "没有适用程序时继续普通工具流程。side_effects 来自当前工具权限，仅供判断；仍须遵守工具审批。不要沿用历史参数猜测当前需求；固定程序仅适用于原任务。"
                    "pending 必须等待子线程审批或恢复；失败先检查实际状态。结构验收不代表业务目标已完成。")
    if _is_program_node:
        _hist_kept = [m for m in state.messages if m.get("role") != "tool"]
        msgs.extend(_hist_kept)
    else:
        msgs.extend(state.messages)
    if not sp.get(state, "_subgraph"):
        msgs = await session_io.maybe_compress_budget(ctx.agent, state, msgs)
    tail_sizes: dict[str, int] = {}  # T0 遥测：各动态尾巴段 char 数
    if program_directory_text:
        msgs.append({"role": "system", "content": program_directory_text})
        tail_sizes["program_dir"] = len(program_directory_text)
    if program_feedback:
        _feedback_text = "程序反馈（按 id 对应上方能力目录）：" + json.dumps(
            program_feedback, ensure_ascii=False)
        msgs.append({"role": "system", "content": _feedback_text})
        tail_sizes["program_feedback"] = len(_feedback_text)
    tail_sizes.update(apply_injections(ctx.agent, state, msgs))
    from app.graph_runtime.recovery import recovery_feedback
    feedback = recovery_feedback(state)
    if feedback:
        msgs.append({"role": "system", "content": feedback})
    elif issue := sp.get(state, "_verify_issue"):
        msgs.append({"role": "system", "content": (
            f"上一工具结果未通过验证：{issue}。请检查原始结果，修正参数、实现或改用其它工具继续完成任务；"
            "验证通过前不要把该结果当作已完成。")})
    _sigs = sp.get(state, "_recent_tool_sigs") or []
    if len(_sigs) >= 3 and _sigs[-1] == _sigs[-2] == _sigs[-3] \
            and sp.get(state, "_dup_sig") != _sigs[-1]:
        sp.set(state, "_dup_sig", _sigs[-1])
        _dup_tool = _sigs[-1].split("|", 1)[0]
        sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
            f"引擎拦截：{_dup_tool} 已用相同参数连续调用 3 次，已要求换思路")
        logger.info(f"[dup:{state.thread_id[-8:]}] 重复调用检测命中 {_dup_tool}，注入改道提示")
        msgs.append({"role": "system", "content": (
            f"⚠ 你已经用**完全相同的参数**连续调用 {_dup_tool} 三次——再调一次也不会有新结果。\n"
            "立刻改道：① 换参数（更精确的关键词/路径/范围）；② 换工具；③ 如果已有足够信息，"
            "直接给出阶段性结论，不要继续探索。")})
    if sp.get(state, "_break_thinking_loop"):
        sp.pop(state, "_break_thinking_loop", None)
        logger.info(f"[think-loop:{state.thread_id[-8:]}] 注入打破循环指令")
        msgs.append({"role": "system", "content": (
            "[警告] 你已经连续重复了相同的思考内容，继续思考不会产生新结果。"
            "立刻行动：1) 如果已有可用信息，直接调用工具执行；"
            "2) 如果工具被锁定，换用其他可用工具；"
            "3) 如果信息足够，直接给出最终回答。不要再次重复刚才的思考。")})
    if sp.get(state, "_invalid_params_soft_lock"):
        _bad_tool = sp.pop(state, "_invalid_params_soft_lock", None)
        sp.set(state, "_invalid_params_streak", 0)
        logger.info(f"[param-lock:{state.thread_id[-8:]}] 注入参数修正提醒（工具={_bad_tool}）")
        msgs.append({"role": "system", "content": (
            f"⚠ 你已连续多次给工具「{_bad_tool}」传入无法通过校验的参数。不要再原样重试——"
            "请：① 严格按工具 schema 的字段名/类型/必填项重新组织参数（缺哪个补哪个，类型不对就换类型）；"
            "② 不确定的字段先查会话内工具目录的参数说明；③ 若参数确实无法满足，换用其他工具或向用户澄清。")})
    try:
        _left = state.max_steps - state.step_count
        if _left > 0 and _left <= max(2, int(state.max_steps * 0.3)) \
                and not sp.get(state, "_step_budget_hinted"):
            sp.set(state, "_step_budget_hinted", True)
            logger.info(f"[budget:{state.thread_id[-8:]}] 剩余步数提示：还剩 {_left} 步")
            msgs.append({"role": "system", "content": (
                f"⚠ 本轮执行预算只剩 {_left} 步（上限 {state.max_steps}）。"
                "请立刻收敛：优先产出已有进展的阶段性结论，不要再开启新的探索分支；"
                "确实还没做完的部分，说明清楚还差什么（用户可回复「继续」从断点续跑）。")})
    except Exception:  # noqa: BLE001 - 预算提示失败不影响主流程
        pass
    _rh = sp.pop(state, "_recovery_hint", None)
    if _rh:
        msgs.append({"role": "system", "content": f"⚠ 策略调整提示：{_rh}"})
    if tail_sizes:
        _ts = " ".join(f"{k}={v}" for k, v in tail_sizes.items())
        _p0 = len(msgs[0].get("content", "")) if msgs else 0
        _p1 = len(msgs[1].get("content", "")) if len(msgs) > 1 else 0
        _p2 = len(msgs[2].get("content", "")) if len(msgs) > 2 else 0
        logger.info(f"[tail_sizes:{state.thread_id[-8:]}] {_ts} | total_dynamic={sum(tail_sizes.values())} | prefix sys={_p0} skillcat={_p1} toolcat={_p2}")
    import hashlib as _hl
    def _md5(s): return _hl.md5(str(s).encode("utf-8")).hexdigest()[:8]
    _prefix_blob = (msgs[0].get("content", "") if msgs else "") + (msgs[1].get("content", "") if len(msgs) > 1 else "") + (msgs[2].get("content", "") if len(msgs) > 2 else "")
    _hist_summary = "|".join(
        f"{m.get('role','?')}:{len(str(m.get('content','') or ''))}:{len(m.get('tool_calls') or [])}"
        for m in state.messages
    )
    _hist_head_summary = "|".join(
        f"{m.get('role','?')}:{len(str(m.get('content','') or ''))}:{len(m.get('tool_calls') or [])}"
        for m in state.messages[:24]
    )  # 锚头（frozen anchor=12轮×2）
    _tools_for_md5 = ctx._build_tools(state.thread_id)
    _tools_summary = "|".join(t["function"]["name"] for t in _tools_for_md5)
    logger.info(f"[preq:{state.thread_id[-8:]}] prefix_md5={_md5(_prefix_blob)} hist_head_md5={_md5(_hist_head_summary)} hist_md5={_md5(_hist_summary)} hist_msgs={len(state.messages)} tools_md5={_md5(_tools_summary)} tools_count={len(_tools_for_md5)}")
    cb = ctx._stream_cb_ctx.get()
    cb_r = ctx._reasoning_cb_ctx.get()
    if sp.get(state, "_subgraph"):
        cb = None  # 子图运行：不向上层主图 SSE 抛 token（避免污染主对话流）
        cb_r = None
    msgs = session_io.repair_tool_pairs(msgs)
    _nc = sp.get(state, "_node_cfg") or {}
    _np = _nc.get("prompt") if isinstance(_nc, dict) else None
    if _np:
        msgs.append({"role": "user", "content": str(_np)})
    if _is_program_node:
        _outs = sp.get(state, "_node_out") or {}
        _PROG_NODE_OUT_MAX = int(os.environ.get("SA_PROG_NODE_OUT_MAX", "0"))
        def _truncate(text: str, limit: int) -> str:
            if limit <= 0 or len(text) <= limit:
                return text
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
    _m = ctx._active_model()
    result = None  # 初始化：3 次 LLM 调用全超时后仍为 None，据此优雅降级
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
        _tools_for_round = ctx._build_tools(state.thread_id)
        if _is_program_node:
            _tools_for_round = []
        _round_extra_body = None
        if sp.get(state, "_chat_only"):
            _tools_for_round = []
            if session_io._active_is_local(ctx.agent):
                _round_extra_body = {"chat_template_kwargs": {"enable_thinking": False}}
            if not sp.get(state, "_chat_only_hinted"):
                sp.set(state, "_chat_only_hinted", True)
                msgs.append({"role": "system", "content":
                    "当前为纯对话模式：不要调用任何工具、不要读写文件，直接用自然语言简洁回答。"})
        if sp.get(state, "_read_only"):
            from app.services.write_ops import read_tool_allowed
            _tools_for_round = [
                tool for tool in (_tools_for_round or [])
                if read_tool_allowed(tool.get("function", {}).get("name", ""), ctx.registry)
            ]
            msgs.append({"role": "system", "content": "当前为只读隔离模式：仅允许读取与检索，不执行命令、不修改文件。"})
        if _tools_for_round and _RETRIEVAL_MAX > 0 and sp.get(state, _RETRIEVAL_COUNT, 0) >= _RETRIEVAL_MAX:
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
            logger.info(f"[llm:{state.thread_id[-8:]}] 节点超时（>{_NODE_TIMEOUT:.0f}s），注入提示重试")
            sp.set(state, "_llm_timeout", True)
            msgs.append({"role": "system", "content":
                "⚠ 模型响应超时，请直接基于已有信息给出简短回答，或说明需要稍后重试，不要继续等待。"})
            continue
        except Exception as exc:  # noqa: BLE001 - API 错误/上下文超限等必须捕获，否则整图崩溃前端转圈
            err_msg = f"{type(exc).__name__}: {exc}"
            logger.info(f"[llm:{state.thread_id[-8:]}] 调用异常: {err_msg}")
            if "context" in err_msg.lower() and ("length" in err_msg.lower() or "exceed" in err_msg.lower() or "window" in err_msg.lower()):
                sp.set(state, "_context_overflow", True)
                sp.set(state, "_llm_error", err_msg)
                break
            if isinstance(exc, (LLMError, NonRetryableError)):
                sp.set(state, "_llm_error", err_msg)
                break
            sp.set(state, "_llm_error", err_msg)
            if _attempt < 2:
                msgs.append({"role": "system", "content":
                    f"⚠ 模型调用出错（{type(exc).__name__}），请简化回答后重试。"})
                continue
            break
        sp.set(state, LAST_MODEL_KEY, _m)
        if result.usage:
            sp.set(state, LAST_USAGE_KEY, result.usage)
            _u = result.usage
            _t = (_u.get("total_tokens") or
                  (_u.get("prompt_tokens", 0) + _u.get("completion_tokens", 0)) or 0)
            state.total_tokens = state.total_tokens + (_t or 0)
            _budget = int(get_config().graph.max_task_tokens)
            if (_budget > 0 and state.total_tokens > _budget
                    and not sp.get(state, "_budget_hit")):
                sp.set(state, "_budget_hit", True)
                state.done = True
                logger.info(f"[budget:{state.thread_id[-8:]}] token 预算熔断："
                      f"{state.total_tokens} > {_budget}，本轮任务终止")
            _cr = (_u.get("cache_read_tokens") or _u.get("prompt_cache_hit_tokens")
                   or (_u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
            _ci = (_u.get("cache_creation_tokens") or _u.get("cache_creation_input_tokens") or 0)
            _pin = _u.get("prompt_tokens") or 0
            state.cache_read_tokens = state.cache_read_tokens + (_cr or 0)
            state.cache_creation_tokens = state.cache_creation_tokens + (_ci or 0)
            state.input_tokens = state.input_tokens + (_pin or 0)
            sp.set(state, LAST_INPUT_KEY, _preview_input(msgs))
            _u = result.usage
            _hr = (state.cache_read_tokens / state.input_tokens
                   if state.input_tokens else 0.0)
            logger.info(f"[llm:{state.thread_id[-8:]}] {_m} in={_u.get('prompt_tokens')} "
                  f"out={_u.get('completion_tokens')} 命中={sp.get(state, 'cache_read_tokens', 0)} "
                  f"命中率={round(_hr, 4)} 耗时={time.time() - _t0:.1f}s "
                  f"step={state.step_count}")
        cleaned, thoughts = ctx._cot.extract(result.content)
        if result.reasoning:
            thoughts = [result.reasoning] + thoughts
        if thoughts:
            state.thinking_logs.extend(thoughts)
            ctx.agent._check_thinking_loop(state)
        assistant_msg: Dict[str, Any] = {"role": "assistant", "content": cleaned}
        if result.reasoning:
            assistant_msg["reasoning_content"] = result.reasoning
        if result.tool_calls:
            calls = []
            _kept_raw = []
            for tc in result.tool_calls:
                fn = tc["function"]
                if not (fn.get("name") or "").strip():
                    sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                        "引擎过滤：丢弃空名工具调用（provider 畸形输出）")
                    continue
                _kept_raw.append(tc)
                _args, _warn = parse_tool_args(fn["arguments"], fn["name"])
                if _warn:
                    sp.setdefault(state, ENGINE_WARNS_KEY, []).append(_warn)
                calls.append({
                    "action": fn["name"],
                    "args": _args,
                    "id": tc["id"],
                })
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
                    continue
            if ctx.active_groups is not None:
                visible = {t["function"]["name"] for t in ctx._build_tools(state.thread_id)}
                missing_groups = set()
                for c in calls:
                    if c["action"] in ("activate_tools", "enable_tool_group"):
                        continue
                    if c["action"] not in visible:
                        src = ctx.registry.tool_source(c["action"])
                        if src and src != "_legacy":
                            missing_groups.add(src)
                if missing_groups:
                    user_text = _last_user_text(state)
                    gated = {g for g in missing_groups if g in _INTENT_GATED_GROUPS}
                    if gated and not _has_intent_signal(gated, user_text):
                        _denials = sp.get(state, "_gated_denials", 0) + 1
                        sp.set(state, "_gated_denials", _denials)
                        if _denials <= _GATED_DENIAL_LIMIT:
                            sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                                f"引擎拦截自动激活工具组 {sorted(gated)}（用户未表达相关意图，疑似误调）")
                            missing_groups -= gated
                            msgs.append({"role": "system", "content": _GATED_INTENT_HINT})
                    if missing_groups:
                        root_tid = state.thread_id.rsplit(":sub:", 1)[0] if ":sub:" in state.thread_id else state.thread_id
                        tmap = getattr(ctx, "_thread_active_groups", None)
                        if tmap is None:
                            tmap = {}
                            ctx._thread_active_groups = tmap
                        tmap.setdefault(root_tid, set()).update(missing_groups)
                        agent_obj = getattr(ctx, "agent", None)
                        if agent_obj is not None and hasattr(agent_obj, "_thread_active_groups"):
                            agent_obj._thread_active_groups.setdefault(root_tid, set()).update(missing_groups)
                        sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                            f"引擎自动为当前会话激活工具组 {sorted(missing_groups)}（模型请求了未加载工具）")
                    continue  # 重发本轮 chat，带新 tools（模型可见后即可调用）
            state.tool_calls = calls
            assistant_msg["tool_calls"] = _kept_raw  # 过滤后的声明（与 role=tool 回包严格配对）
            _out_parts = []
            if cleaned:
                _out_parts.append(cleaned[:700])
            if calls:
                _out_parts.append("🔧 调用: " + ", ".join(c["action"] for c in calls))
            sp.set(state, LAST_OUTPUT_KEY, "\n".join(_out_parts) if _out_parts else "(空响应)")
            if not assistant_msg.get("reasoning_content"):
                assistant_msg["reasoning_content"] = (
                    "".join(thoughts) if thoughts else _REASONING_FALLBACK
                )
            break
        if not cleaned.strip() and not result.tool_calls:
            if _attempt < 2:
                logger.info(f"[llm:{state.thread_id[-8:]}] 空完成（无文本/无工具），注入提示重试")
                msgs.append({"role": "system", "content":
                    "⚠ 你上一条回复内容为空。请直接用简短中文给出最终答复：说明刚完成了"
                    "什么操作、结果如何；不要留空，也不要再调用工具。"})
                continue
        _q = _answer_quality_gate(state, cleaned)
        if _q is not None:
            if "nudge" in _q:
                sp.setdefault(state, ENGINE_WARNS_KEY, []).append(
                    "引擎拦截：收尾回答质量未达标（" + ", ".join(_q["issues"]) + "），已要求重写")
                msgs.append({"role": "system", "content": _q["nudge"]})
                continue
            for _k, _v in _q.get("tags", {}).items():
                state.scratchpad[_k] = _v
        if not _is_program_node:
            state.done = True
        break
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
            from app.infra.errors import friendly_error_message
            logger.error("[llm-error:%s] %s", state.thread_id[-8:], _err)
            _fb = f"⚠ {friendly_error_message(_err)}"
        state.done = True
        state.messages.append({"role": "assistant", "content": _fb})
        return state
    if not state.tool_calls and not _is_program_node:
        state.done = True
    state.messages.append(assistant_msg)
    return state
