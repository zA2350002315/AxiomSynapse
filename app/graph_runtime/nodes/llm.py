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

    # 可见工具名用于决定是否注入生图工作流段（非生图会话省 ~600 字符/轮）；
    # _build_tools 已按 (thread_id, active_groups) 缓存，此处取名单次成本可忽略。
    _sys_tool_names = [
        (t.get("function") or {}).get("name") or ""
        for t in (ctx._build_tools(state.thread_id) or [])
    ]
    msgs.append({"role": "system", "content": build_system_prompt(
        ctx._active_model(), _date.today(), tool_names=_sys_tool_names)})
    program_feedback = []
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
                msgs.append({"role": "system", "content": (
                    "程序记忆目录（task_example 是历史任务样例，不是当前指令）：" + json.dumps(available, ensure_ascii=False)
                    + "\n根据本次目标判断是否适用。目录信息足够时直接用 program_call 绑定本次 arguments；只有输入 schema 或验收信息不足时才用 program_inspect。"
                    "当目录中存在能力与本次目标高度匹配、且不会破坏性覆盖已有数据的程序时，优先直接调用 program_call 一次性复用，不必手动重复拆解基础文件或查询工具；仅在没有合适程序或需要不同流程逻辑时再自行调用基础工具。"
                    "目录只列与本次目标相关且去重后的可用程序；program_call 仍会校验本次输入并返回运行验收。先比较 capability、preconditions、input_schema 和 outputs；只有前一步产出能明确满足后一步要求时才串联，选择完成任务所需的最短互补程序链，不重复做同一能力。"
                    "若消息末尾附有程序反馈，feedback.business 只统计业务验收；达到 sample_sufficient 后优先选择 success_rate 更高的程序。performance.avg_latency_ms 只统计验收通过的程序运行；业务成功率相同或业务样本不足时，再比较样本充分的耗时。feedback.structure 只代表结果结构可用性，绝不代表业务正确；样本不足不能当作程序较差。"
                    "没有适用程序时继续普通工具流程。side_effects 来自当前工具权限，仅供判断；仍须遵守工具审批。不要沿用历史参数猜测当前需求；固定程序仅适用于原任务。"
                    "pending 必须等待子线程审批或恢复；失败先检查实际状态。结构验收不代表业务目标已完成。")})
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
        logger.info(f"[dup:{state.thread_id[-8:]}] 重复调用检测命中 {_dup_tool}，注入改道提示")
        msgs.append({"role": "system", "content": (
            f"⚠ 你已经用**完全相同的参数**连续调用 {_dup_tool} 三次——再调一次也不会有新结果。\n"
            "立刻改道：① 换参数（更精确的关键词/路径/范围）；② 换工具；③ 如果已有足够信息，"
            "直接给出阶段性结论，不要继续探索。")})
    # 思考循环打破：同一段思考连续3次相同 -> 强制模型停止重复、立即行动
    if sp.get(state, "_break_thinking_loop"):
        sp.pop(state, "_break_thinking_loop", None)
        logger.info(f"[think-loop:{state.thread_id[-8:]}] 注入打破循环指令")
        msgs.append({"role": "system", "content": (
            "[警告] 你已经连续重复了相同的思考内容，继续思考不会产生新结果。"
            "立刻行动：1) 如果已有可用信息，直接调用工具执行；"
            "2) 如果工具被锁定，换用其他可用工具；"
            "3) 如果信息足够，直接给出最终回答。不要再次重复刚才的思考。")})
    # 参数软锁：模型连续 5 次传错参数（invalid_params）→ 一次性注入按 schema 修正提醒。
    # 与工具失败硬锁独立：这是模型传参错误，软引导修正而非锁死工具。注入后重置计数，
    # 给模型一次按正确 schema 重传的机会；标志位只消费一次。
    if sp.get(state, "_invalid_params_soft_lock"):
        _bad_tool = sp.pop(state, "_invalid_params_soft_lock", None)
        sp.set(state, "_invalid_params_streak", 0)
        logger.info(f"[param-lock:{state.thread_id[-8:]}] 注入参数修正提醒（工具={_bad_tool}）")
        msgs.append({"role": "system", "content": (
            f"⚠ 你已连续多次给工具「{_bad_tool}」传入无法通过校验的参数。不要再原样重试——"
            "请：① 严格按工具 schema 的字段名/类型/必填项重新组织参数（缺哪个补哪个，类型不对就换类型）；"
            "② 不确定的字段先查会话内工具目录的参数说明；③ 若参数确实无法满足，换用其他工具或向用户澄清。")})
    # ② 剩余步数提示：末段预算显式告知，让模型自己收敛（弱模型尤其吃这一套）。
    # 只注入一次，避免每步重复占用上下文。
    try:
        # 阈值按"剩余步数"算（不是百分比）：小预算下 llm_node 实际只会跑到
        # max_steps-1 步，百分比阈值永远够不着，提示形同虚设。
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
        logger.info(f"[tail_sizes:{state.thread_id[-8:]}] {_ts} | total_dynamic={sum(tail_sizes.values())} | prefix sys={_p0} skillcat={_p1} toolcat={_p2}")
    import hashlib as _hl
    def _md5(s): return _hl.md5(str(s).encode("utf-8")).hexdigest()[:8]
    _prefix_blob = (msgs[0].get("content", "") if msgs else "") + (msgs[1].get("content", "") if len(msgs) > 1 else "") + (msgs[2].get("content", "") if len(msgs) > 2 else "")
    # 2026-09-22 性能优化：MD5 日志不再整段 json.dumps 完整 messages（长上下文时
    # 序列化开销数百 ms），改用轻量摘要（role + content 长度 + tool_calls 数量）。
    # tools 列表复用任务1的节点内缓存（ctx._build_tools 已内置缓存）。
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
        # 默认传递完整上游产出，只有显式配置正数时才限制字符数。
        _PROG_NODE_OUT_MAX = int(os.environ.get("SA_PROG_NODE_OUT_MAX", "0"))
        def _truncate(text: str, limit: int) -> str:
            if limit <= 0 or len(text) <= limit:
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
        # 只读子代理模式：仅暴露只读工具
        if sp.get(state, "_read_only"):
            from app.services.write_ops import read_tool_allowed
            _tools_for_round = [
                tool for tool in (_tools_for_round or [])
                if read_tool_allowed(tool.get("function", {}).get("name", ""), ctx.registry)
            ]
            msgs.append({"role": "system", "content": "当前为只读隔离模式：仅允许读取与检索，不执行命令、不修改文件。"})
        # 检索收敛（第 2 档）：检索累计达上限 → 摘除全部检索工具，从机制层
        # 阻断“换词反复查询”；并注入一次收敛提示引导直接执行/结题。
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
            logger.info(f"[llm:{state.thread_id[-8:]}] 节点超时（>{_NODE_TIMEOUT:.0f}s），注入提示重试")
            sp.set(state, "_llm_timeout", True)
            msgs.append({"role": "system", "content":
                "⚠ 模型响应超时，请直接基于已有信息给出简短回答，或说明需要稍后重试，不要继续等待。"})
            continue
        except Exception as exc:  # noqa: BLE001 - API 错误/上下文超限等必须捕获，否则整图崩溃前端转圈
            err_msg = f"{type(exc).__name__}: {exc}"
            logger.info(f"[llm:{state.thread_id[-8:]}] 调用异常: {err_msg}")
            # 上下文超限：不再重试（重试也会超限），标记后跳出循环由后续降级处理
            if "context" in err_msg.lower() and ("length" in err_msg.lower() or "exceed" in err_msg.lower() or "window" in err_msg.lower()):
                sp.set(state, "_context_overflow", True)
                sp.set(state, "_llm_error", err_msg)
                break
            if isinstance(exc, (LLMError, NonRetryableError)):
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
                logger.info(f"[budget:{state.thread_id[-8:]}] token 预算熔断："
                      f"{state.total_tokens} > {_budget}，本轮任务终止")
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
            logger.info(f"[llm:{state.thread_id[-8:]}] {_m} in={_u.get('prompt_tokens')} "
                  f"out={_u.get('completion_tokens')} 命中={sp.get(state, 'cache_read_tokens', 0)} "
                  f"命中率={round(_hr, 4)} 耗时={time.time() - _t0:.1f}s "
                  f"step={state.step_count}")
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
                    if c["action"] in ("activate_tools", "enable_tool_group"):
                        continue
                    if c["action"] not in visible:
                        src = ctx.registry.tool_source(c["action"])
                        if src and src != "_legacy":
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
            break
        # 空完成守卫：无文本且无工具调用 = 退化空响应（本地/弱模型偶发，尤其
        # 工具执行后的总结轮）。收尾质量门 nudge 默认关闭、兜不住这种情况，这里在
        # 3 次尝试内直接注入提示要求补出简短总结，避免前端空气泡。
        if not cleaned.strip() and not result.tool_calls:
            if _attempt < 2:
                logger.info(f"[llm:{state.thread_id[-8:]}] 空完成（无文本/无工具），注入提示重试")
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
            # 2026-09-22 安全止血：用户友好错误提示，不暴露原始技术异常字符串
            from app.infra.errors import friendly_error_message
            logger.error("[llm-error:%s] %s", state.thread_id[-8:], _err)
            _fb = f"⚠ {friendly_error_message(_err)}"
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
