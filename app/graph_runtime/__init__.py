"""graph_runtime.py — 状态-突触图装配（从 agent_engine.py 解耦）。

build_graph(agent) 把 planner/llm/tool/verify/fan/final 节点与 router 注册到
SynapseGraph。闭包深度引用 ToolAgent 状态，故统一以 agent 参数透传（self. -> agent.）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional
from collections import deque

from app.memory import retrieval# 相关性计分（_mark_plan_by_text 子图打勾用）
from app.config import get_config
from app.services.state_schema import sp
from app.infra.errors import (
    ErrorContext, classify_error, is_retryable, log_error,
    make_error_response, transient_error, permanent_error, state_error,
)
from .path_guard import normalize_path_args as _normalize_path_args
from .loop_guard import (
    RETRIEVAL_MAX as _RETRIEVAL_MAX,
    RETRIEVAL_COUNT as _RETRIEVAL_COUNT,
    RETRIEVAL_HINTED as _RETRIEVAL_HINTED,
    RETRIEVAL_TOOLS as _RETRIEVAL_TOOLS,
    is_retrieval_tool as _is_retrieval_tool,
    args_key as _args_key,
    SEM_SIM_WINDOW as _SEM_SIM_WINDOW,
    SEM_SIM_FLOOR as _SEM_SIM_FLOOR,
    SEM_LOCK_N as _SEM_LOCK_N,
    token_sig as _token_sig,
    jaccard as _jaccard,
)
from .artifacts import (
    publish_image_artifacts as _publish_image_artifacts,
    is_empty_yield as _is_empty_yield,
    is_deliverable as _is_deliverable,
    art_reg_image as _art_reg_image,
    art_reg_file as _art_reg_file,
    preview_input as _preview_input,
    WRITE_ACTIONS as _WRITE_ACTIONS,
    MIN_YIELD_CHARS as _MIN_YIELD_CHARS,
    STATE_CHANGE_TOOLS as _STATE_CHANGE_TOOLS,
    DELIVERABLE_EXTS as _DELIVERABLE_EXTS,
    IMG_EXTS as _IMG_EXTS,
    SKIP_DIR_PARTS as _SKIP_DIR_PARTS,
)
from .quality_gate import (
    has_intent_signal as _has_intent_signal,
    is_untrusted_echo as _is_untrusted_echo,
    raw_tool_echo_issue as _raw_tool_echo_issue,
    plan_pending as _plan_pending,
    reconcile_plan as _reconcile_plan,
    untrusted_blocks as _untrusted_blocks,
    factual_evidence_issue as _factual_evidence_issue,
    refusal_issue as _refusal_issue,
    plan_issue as _plan_issue,
    cite_norm as _cite_norm,
    cite_match as _cite_match,
    cite_num_fuzzy as _cite_num_fuzzy,
    citation_issue as _citation_issue,
    untrusted_echo_issue as _untrusted_echo_issue,
    answer_quality_gate as _answer_quality_gate_impl,
    QUALITY_NUDGE_LIMIT as _QUALITY_NUDGE_LIMIT,
    INTENT_GATED_GROUPS as _INTENT_GATED_GROUPS,
    GATED_DENIAL_LIMIT as _GATED_DENIAL_LIMIT,
    GATED_INTENT_HINT as _GATED_INTENT_HINT,
    URL_RE as _URL_RE,
    FETCH_INTENT_RE as _FETCH_INTENT_RE,
    RAW_ECHO_NUDGE_LIMIT as _RAW_ECHO_NUDGE_LIMIT,
    RAW_ECHO_NUDGE as _RAW_ECHO_NUDGE,
    SOURCE_DECLARATION as _SOURCE_DECLARATION,
    CITE_SEP as _CITE_SEP,
)
from .program_bridge import (
    trigger_program_budget as _trigger_program_budget,
    program_predecessor as _program_predecessor,
    program_successor as _program_successor,
    program_route_or as _program_route_or,
    program_node_cfg as _program_node_cfg,
    program_data_sources as _program_data_sources,
    approval_target as _approval_target,
    wrap_program_node as _wrap_program_node,
)
from .cmd_circuit import (
    is_cmd_exec_tool as _is_cmd_exec_tool,
    cmd_circuit_fails as _cmd_circuit_fails,
    cmd_circuit_should_reject as _cmd_circuit_should_reject,
    cmd_circuit_update as _cmd_circuit_update,
)
from .context import NodeContext
from .nodes import (
    final_node as _final_node_impl,
    fan_node as _fan_node_impl,
    verify_node as _verify_node_impl,
    route_verify as _route_verify_impl,
    route_approval as _route_approval_impl,
    route_fan as _route_fan_impl,
    route_planner as _route_planner_impl,
    route_llm as _route_llm_impl,
    route_tool as _route_tool_impl,
    planner_node as _planner_node_impl,
    llm_node as _llm_node_impl,
    _exec_one as _exec_one_impl,
    tool_node as _tool_node_impl,
)
from .workflow_nodes import (
    start_node as _start_node_impl,
    llm_call_node as _llm_call_node_impl,
    knowledge_node as _knowledge_node_impl,
    code_node as _code_node_impl,
    branch_node as _branch_node_impl,
    answer_node as _answer_node_impl,
    branch_router as _branch_router_fn,
)

logger = logging.getLogger("synapse_agent.graph_runtime")

# ---- 运行时层共享常量/状态（定义下移至此，消除对上层 agent_engine 的向上延迟导入）----
# 强制人工审批：跨实例 A2A 委派属对外操作（可能涉及其它实例的执行/成本/数据），
# 无论全局 HITL 模式（default/full/strict）如何一律先挂起等人确认，不被 full 模式绕过。
# 原定义在 app.agent_engine.__init__（属向上依赖），下移至此紧邻 build_graph 使用处。
FORCE_APPROVE = {"a2a_delegate"}

# 工具锁度量（进程级共享 dict）：{tool_name: {"failure": N, "repeat": N, "semantic": N, "cleared": N}}。
# guard_mixin 写（失败/重复/语义硬锁）、graph_runtime.nodes 写（换路解锁）、
# api_observability 读（/api/tool-locks）。原定义在 guard_mixin，下移至此中性位置。
_tool_lock_metrics: dict = {}


def _answer_quality_gate(state, cleaned):
    """包装：使用本模块的 _QUALITY_NUDGE_LIMIT（支持 monkeypatch）。"""
    return _answer_quality_gate_impl(state, cleaned, quality_nudge_limit=_QUALITY_NUDGE_LIMIT)

# A2A 委派转录标记：``[a2a-dlg:<id>]`` 由 delegate_and_record 写进工具结果字符串，
# 主进程在此提取、回读共享存储、挂到 scratchpad['_a2a_delegations']。
_A2A_DLG_RE = re.compile(r"\[a2a-dlg:([A-Za-z0-9_-]+)\]")


# ---- 工具 TTL 缓存的排除名单：副作用/不可复现类结果永不缓存 ----
# （写类由 is_write_action 动态判定；这里只列语义上"每次调用都必须真执行"的）
_TOOL_CACHE_NO = {
    "code_exec", "powershell",           # 任意执行（同参数也可能不同结果，如打印时间）
    "remember",                          # 写记忆（有副作用，is_write_action 判不到）
    "run_skill_script",                  # 技能脚本执行
    "parallel_delegate", "a2a_delegate",  # 委派（远程成本/状态变更）
    "task_create", "task_done", "task_progress", "task_resume",  # 长程任务状态机
}

# ---- 探索收编（上下文精细度）：读/检索类工具清单 ----
# 连续调用达阈值时提示模型把剩余探索打包成 parallel_delegate 子代理任务——
# 子代理有独立上下文，只在完成时把结论带回主对话；避免"看代码 45 步、
# 中间结果全堆主线程历史"式的上下文污染（2026-08-28 实测案例）。
_EXPLORE_TOOLS = {
    # 2026-09-07：修正——这些是 filesystem MCP 工具，真实存在。
    # 只移除确实不存在的 search_files_recursive。
    "grep_code", "read_text_file", "read_file_lines", "read_tool_output",
    "list_directory", "search_files", "directory_tree",
    "glob_files", "list_allowed_directories", "read_media_file",
}




# 节点级超时（2026-09-04 新增）：包裹 LLM 调用（planner/llm_node），避免上游拥堵时
# 卡死整图。单位秒，0/未设 = 关闭（沿用既有最长 max_steps / token 熔断兜底）。
# 注意：工具调用已有独立的 SA_TOOL_TIMEOUT 护栏（见 _exec_one）；此处专补 LLM 调用空白。
#
# 2026-09-11：改为惰性函数（原模块级常量在 import graph_runtime 时即固化单例，
# 若该导入早于 bootstrap.init() 注入 .env，值永久停在默认；且 reload_config 不生效）。
# 下方 deps 字典在每次节点调用时重建，此时单例必已就绪，读取零额外成本。
def _node_timeout() -> float:
    return float(get_config().graph.node_timeout)


# 规划输出上限（2026-09-06 性能）：planner 只需产出结构化步骤清单（+ expect_tools），
# 实测却常写出 1464+ tok 的长篇规划文本（perfprobe-1 planner 30s / 1464 tok，纯解码
# 成本且无用户可见收益）。限长止损——规划 JSON 被截仍可解析（结构化校验兜底），
# 模型在 llm_node 执行中本就会按需细化。
def _planner_max_tokens() -> int:
    return int(get_config().graph.planner_max_tokens)


from synapse_agent import HumanApprovalNode, SynapseGraph, SynapseState, ToolResult
from synapse_agent.keys import APPROVAL_NOTE_KEY, ENGINE_WARNS_KEY, LAST_INPUT_KEY, LAST_MODEL_KEY, LAST_OUTPUT_KEY, LAST_TOOL_CALL_KEY, LAST_USAGE_KEY, NODE_DETAIL_KEY, TOOL_CALL_KEY
from synapse_agent.llm import _REASONING_FALLBACK  # 工具轮 reasoning 回传占位（与 llm.normalize_input 同源）
from app.services.structured import StructuredOutputError, validate_json
from app.services.write_ops import (
    is_query_request as _is_query_request,
    is_write_action as _is_write_action,
)
from app.services import skills_lib
from app.models.image_backends import extract_image_urls
from app.models.image_backends import publish_local_image

# ---- 工具边界产物发布契约（类级） ----
# 工具结果/最终回复里出现的**本地图片文件**（绝对路径 / file:// 链接）对前端不可见：
from app.memory import session_io
from app.services.injection import apply_injections
from app.memory.store import TRUSTED_SOURCES
from app.services import artifacts# 产物登记册：图片/文件落盘采集
from app.tools_builtin import (
    PLANNER_PROMPT, REFUSAL_NUDGE,
    HALLUCINATION_NUDGE_HARD,
    build_system_prompt, build_planner_prompt,
    _asserts_specifics, _is_refusal, _session_used_tools, _last_user_text,
    _offload_tool_output, _extract_citable_tokens, PlannerOutput,
    _PATH_PAT, _CITE_URL,
)
from app.services.tool_args import parse_tool_args, validate_and_coerce

def _record_rollback_snapshot(agent, node_name: str, state: "SynapseState") -> None:
    """on_node_end 钩子：每节点结束深拷贝存档到 agent._rollback_history，供回滚用。

    仅存元信息 + state 本体（state 含完整 messages/scratchpad，回滚时整体还原）。
    失败静默吞掉，绝不污染主流程。
    """
    try:
        hist = agent._rollback_history.setdefault(state.thread_id, [])
        # 预览：最近一条 assistant 内容（截断），否则 tool 结果摘要
        preview = ""
        for m in reversed(state.messages):
            if m.get("role") == "assistant" and m.get("content"):
                preview = str(m["content"])[:80]
                break
            if m.get("role") == "tool" and m.get("content"):
                preview = f"[tool:{m.get('name', '?')}] " + str(m["content"])[:80]
                break
        # 复用 step_saver 刚由 save() 建好的深拷贝（core.py 已将 save 提到 end_hooks 之前），
        # 避免每节点二次整态深拷贝。peek 返回存储对象引用（saver 从不原地 mutate 其存储项，
        # 下节点整体替换 dict 项后本引用仍指向历史快照，无状态污染）。
        saver = getattr(agent, "_step_saver", None)
        snap = saver.peek(state.thread_id) if saver is not None and hasattr(saver, "peek") else None
        if snap is None:
            snap = state.model_copy(deep=True)
        hist.append({
            "state": snap,
            "node": node_name,
            "step_count": state.step_count,
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "preview": preview,
        })
        _MAX = int(get_config().misc.rollback_keep)
        if len(hist) > _MAX:
            del hist[:len(hist) - _MAX]
    except Exception as exc:  # noqa: BLE001 - 快照异常绝不影响主流程
        logger.error("[rollback] 快照记录异常: %s: %s", type(exc).__name__, exc)


# ---------------------------------------------------------------------------




def build_graph(agent, *, spec: Optional[Dict[str, Any]] = None,
                assign_global: bool = True) -> "SynapseGraph":
    """装配图。返回构建出的 SynapseGraph。

    - ``spec``：显式拓扑（程序物化用）。缺省读 ``agent.graph_spec``，仍为空则回落
      ``_load_graph_spec()`` 默认拓扑。
    - ``assign_global``：False 时**不写** ``agent.app``——供程序运行构建"局部图"，
      避免并发会话的默认 loop 被交错切走（2026-09-11 并发污染修复）。调用方把返回的
      图显式传给 ``_run_impl(app=...)``。局部图挂**克隆的** tracer/ledger：单例观测器
      换图会摘掉并发默认 loop 的 run 包装（trace 静默丢失），克隆体共享事件缓冲与
      per-thread 累计态、各自持图。
    """
    # 图内每节点 checkpoint 用内存 saver（每步快照，快）；SQLite 持久化只在 _finalize 落盘
    # （避免每步写盘 + 并发锁冲突；重启恢复靠 SQLite，见 _restore_session）
    app = SynapseGraph(state_schema=SynapseState,
                       checkpoint_saver=agent._step_saver)

    # P0-2 节点闭包解耦：将 agent 的依赖注入到 NodeContext 中
    # 节点函数通过 ctx 访问依赖，不再直接引用 agent
    ctx = NodeContext.from_agent(agent)
    # 保存活动 ctx 到 agent：运行时切换 hitl_mode（set_hitl_mode）需即时回写到
    # 本闭包读取的 ctx，否则节点仍按图构建时缓存的旧模式审批，必须重启才生效。
    if assign_global:
        agent._node_ctx = ctx
    # ctx.graph_spec 与下方装配消费的 spec 保持同一对象（见 spec 解析块）

    # ------------------------------------------------------------------
    # 计划完成度校验（2026-08-28 根治「任务没做完就自己停止」）
    # ------------------------------------------------------------------
    # 原实现里「是否完成」完全由模型决定：llm_node 见到不带 tool_calls 的纯文本
    # 就无条件 done=True（旧 :648），planner 生成的计划只是提示文本，引擎从不校验——
    # 实测 43 次有计划任务中 23 次（53%）漏做步骤仍标记成功。
    # 根治方式：把判定权拿回引擎——plan 存 expect_tools 契约，工具执行即打勾，
    # 收尾时若仍有过期待办步骤则**拦截**（不设 done），强制模型继续。
    def _mark_plan_step(state: SynapseState, tool_name: str, has_output: bool = True) -> None:
        """工具执行 → 步骤打勾。

        精确匹配优先（expect_tools 含该工具）；无匹配时**进度式兜位**：给最早的
        待办步骤打勾——planner 的工具预测不可靠（弱模型常态，实测预测 http_get
        实际走 web_fetch，导致已完成步骤被永久判待办、连环误拦截）。放行方向
        的误差（提前打勾）代价远小于拦截方向（误拦 + 强制重做）。

        兜位闸门（2026-09-02 审计修复）：兜位不加判据会在"反复失败/循环"时把
        计划洗白（全勾完但任务没完成，收尾门失效）：
        ① **有效产出**：本次工具调用无实质输出 → 不打勾；
        ② **循环保护**：同一工具连续多次都落到兜位（疑似反复失败无进展）→
           停止打勾放行（原累计 `_plan_loop_watch` 供收尾门判定，但全项目无消费者=
           死计数器，2026-09-06 审查删除累计、保留暂停打勾行为）。
        """
        plan = state.plan
        if not isinstance(plan, list):
            return
        pending = [s for s in plan
                   if isinstance(s, dict) and not s.get("done") and s.get("expect_tools")]
        if not pending:
            return
        for s in pending:
            if tool_name in (s.get("expect_tools") or []):
                s["done"] = True
                logger.info("[plan:%s] ✓ %s → 完成步骤「%s」", state.thread_id[-8:], tool_name, s.get('goal','')[:28])
                return
        # ——— 兜位闸门：无产出 / 疑似循环 时不打勾，避免把计划勾空仅靠"兜位" ———
        if not has_output:
            logger.info("[plan:%s] ⊘ %s 无有效产出，跳过兜位打勾", state.thread_id[-8:], tool_name)
            return
        sigs = sp.get(state, "_recent_tool_sigs") or []
        same_streak = sum(1 for s in sigs[-4:]
                          if str(s).split("|", 1)[0] == tool_name)
        if same_streak >= 3:  # 最近 4 次里同一工具 ≥3 次 → 疑似无进展循环，暂停打勾
            logger.info("[plan:%s] ⊘ %s 连续 %d 次兜位，疑似循环无进展，暂停打勾", state.thread_id[-8:], tool_name, same_streak)
            return
        s = pending[0]
        s["done"] = True
        logger.info("[plan:%s] ✓ %s（非预测工具，进度式）→ 完成步骤「%s」", state.thread_id[-8:], tool_name, s.get('goal','')[:28])

    def _mark_plan_by_text(state: SynapseState, text: str) -> None:
        """按任务/结果文本给计划步骤打勾（子图执行路径专用）。

        fan-out 子任务的工具有**跑在子图里**，主图 tool_node 看不到 → 主计划永远
        勾不上 → 收尾门误报"N 步未完成"（实测：5 个工具全跑完了却报 4 步未完成）。
        这里用相关性把子任务文本对回主计划的步骤（goal 命中最高且 >0 者优先，
        全都无关时退回最早待办——与 _mark_plan_step 同一放行优先的取舍）。
        """
        plan = state.plan
        if not isinstance(plan, list) or not text:
            return
        pending = [s for s in plan
                   if isinstance(s, dict) and not s.get("done") and s.get("expect_tools")]
        if not pending:
            return
        best, best_rel = None, 0.0
        for s in pending:
            rel = retrieval.relevance(s.get("goal", ""), str(text))
            if rel > best_rel:
                best, best_rel = s, rel
        target = best or pending[0]
        target["done"] = True
        logger.info("[plan:%s] ✓ 子图产出 → 完成步骤「%s」(rel=%.2f)", state.thread_id[-8:], target.get('goal','')[:28], best_rel)

    async def planner_node(state: SynapseState) -> SynapseState:
        return await _planner_node_impl(state, ctx, {
            "build_system_prompt": build_system_prompt,
            "build_planner_prompt": build_planner_prompt,
            "session_io": session_io,
            "validate_json": validate_json,
            "PlannerOutput": PlannerOutput,
            "StructuredOutputError": StructuredOutputError,
            "_NODE_TIMEOUT": _node_timeout(),
            "_PLANNER_MAX_TOKENS": _planner_max_tokens(),
            "LAST_MODEL_KEY": LAST_MODEL_KEY,
            "LAST_USAGE_KEY": LAST_USAGE_KEY,
            "NODE_DETAIL_KEY": NODE_DETAIL_KEY,
        })

    async def route_planner(state: SynapseState) -> str:
        return await _route_planner_impl(state, ctx)

    async def llm_node(state: SynapseState) -> SynapseState:
        return await _llm_node_impl(state, ctx, {
            "TOOL_CALL_KEY": TOOL_CALL_KEY,
            "build_system_prompt": build_system_prompt,
            "apply_injections": apply_injections,
            "ENGINE_WARNS_KEY": ENGINE_WARNS_KEY,
            "_RETRIEVAL_COUNT": _RETRIEVAL_COUNT,
            "_RETRIEVAL_MAX": _RETRIEVAL_MAX,
            "_RETRIEVAL_HINTED": _RETRIEVAL_HINTED,
            "_is_retrieval_tool": _is_retrieval_tool,
            "NODE_DETAIL_KEY": NODE_DETAIL_KEY,
            "session_io": session_io,
            "_program_data_sources": _program_data_sources,
            "_NODE_TIMEOUT": _node_timeout(),
            "LAST_MODEL_KEY": LAST_MODEL_KEY,
            "LAST_USAGE_KEY": LAST_USAGE_KEY,
            "LAST_INPUT_KEY": LAST_INPUT_KEY,
            "LAST_OUTPUT_KEY": LAST_OUTPUT_KEY,
            "_preview_input": _preview_input,
            "parse_tool_args": parse_tool_args,
            "_INTENT_GATED_GROUPS": _INTENT_GATED_GROUPS,
            "_GATED_DENIAL_LIMIT": _GATED_DENIAL_LIMIT,
            "_GATED_INTENT_HINT": _GATED_INTENT_HINT,
            "_has_intent_signal": _has_intent_signal,
            "_last_user_text": _last_user_text,
            "_REASONING_FALLBACK": _REASONING_FALLBACK,
            "_answer_quality_gate": _answer_quality_gate,
        })

    async def route_llm(state: SynapseState) -> str:
        return await _route_llm_impl(state, ctx, {
            "TOOL_CALL_KEY": TOOL_CALL_KEY,
            "FORCE_APPROVE": FORCE_APPROVE,
            "skills_lib": skills_lib,
            "_program_route_or": _program_route_or,
            "_approval_target": _approval_target,
        })

    async def tool_node(state: SynapseState) -> SynapseState:
        return await _tool_node_impl(state, ctx, {
            "TOOL_CALL_KEY": TOOL_CALL_KEY,
            "FORCE_APPROVE": FORCE_APPROVE,
            "ENGINE_WARNS_KEY": ENGINE_WARNS_KEY,
            "logger": logger,
            "_exec_one": _exec_one,
            "_mark_plan_step": _mark_plan_step,
        })

    async def _exec_one(state: SynapseState, call: Dict[str, Any]) -> SynapseState:
        return await _exec_one_impl(state, call, ctx, {
            "_normalize_path_args": _normalize_path_args,
            "ToolResult": ToolResult,
            "APPROVAL_NOTE_KEY": APPROVAL_NOTE_KEY,
            "_TOOL_CACHE_NO": _TOOL_CACHE_NO,
            "_is_write_action": _is_write_action,
            "_A2A_DLG_RE": _A2A_DLG_RE,
            "_publish_image_artifacts": _publish_image_artifacts,
            "_art_reg_image": _art_reg_image,
            "_art_reg_file": _art_reg_file,
            "extract_image_urls": extract_image_urls,
            "_WRITE_ACTIONS": _WRITE_ACTIONS,
            "_args_key": _args_key,
            "LAST_TOOL_CALL_KEY": LAST_TOOL_CALL_KEY,
            "_cmd_circuit_update": _cmd_circuit_update,
            "_is_empty_yield": _is_empty_yield,
            "_offload_tool_output": _offload_tool_output,
            "_extract_citable_tokens": _extract_citable_tokens,
            "_EXPLORE_TOOLS": _EXPLORE_TOOLS,
            "_is_retrieval_tool": _is_retrieval_tool,
            "_RETRIEVAL_COUNT": _RETRIEVAL_COUNT,
            "validate_and_coerce": validate_and_coerce,
        })

    async def route_tool(state: SynapseState) -> str:
        return await _route_tool_impl(state, ctx, {
            "_approval_target": _approval_target,
            "_program_route_or": _program_route_or,
            "LAST_TOOL_CALL_KEY": LAST_TOOL_CALL_KEY,
            "FORCE_APPROVE": FORCE_APPROVE,
        })

    async def verify_node(state: SynapseState) -> SynapseState:
        return await _verify_node_impl(state, ctx, program_predecessor=_program_predecessor)

    async def route_verify(state: SynapseState) -> str:
        return await _route_verify_impl(state, ctx, verify_circuit_break=_verify_circuit_break)


    async def route_approval(state: SynapseState) -> str:
        return await _route_approval_impl(state, ctx)

    async def final_node(state: SynapseState) -> SynapseState:
        return await _final_node_impl(state, ctx)

    async def fan_node(state: SynapseState) -> SynapseState:
        return await _fan_node_impl(state, ctx, mark_plan_by_text=_mark_plan_by_text)

    async def route_fan(state: SynapseState) -> str:
        return await _route_fan_impl(state, ctx)

    # Dify 风格工作流节点（签名 state,ctx，纯增量；默认 loop 不会路由到）
    async def start_node(state: SynapseState) -> SynapseState:
        return await _start_node_impl(state, ctx)

    async def llm_call_node(state: SynapseState) -> SynapseState:
        return await _llm_call_node_impl(state, ctx)

    async def knowledge_node(state: SynapseState) -> SynapseState:
        return await _knowledge_node_impl(state, ctx)

    async def code_node(state: SynapseState) -> SynapseState:
        return await _code_node_impl(state, ctx)

    async def branch_node(state: SynapseState) -> SynapseState:
        return await _branch_node_impl(state, ctx)

    async def answer_node(state: SynapseState) -> SynapseState:
        return await _answer_node_impl(state, ctx)

    # U5: 图可配置化——拓扑（节点/边/router）由 graph_config.json 定义，handler 由代码/技能注册。
    # 注意：若调用方已显式设置 agent.graph_spec（如程序物化 runner.materialize），
    # 则尊重之——否则无条件回落 _load_graph_spec()（默认/手工拓扑）。
    # 这是"Agent 即编译器"路由前置能接管流量的前提：程序拓扑不再被默认拓扑覆盖。
    # 2026-09-11 并发修复：``spec`` 参数显式传入时以其为准（局部图，不读不写
    # agent.graph_spec 全局）；缺省时沿用 agent.graph_spec / 默认拓扑回落。
    # 下方装配循环一律消费 ``spec``（而非 agent.graph_spec）——否则局部图会把
    # 全局默认拓扑装进程序图，spec 参数形同虚设（并发污染的真正根因）。
    if spec is None:
        if getattr(agent, "graph_spec", None) is None:
            agent.graph_spec = agent._load_graph_spec()
        spec = agent.graph_spec
    if any(n.get("__program__") and n.get("handler") == "tool_node" for n in spec["nodes"]):
        import copy
        spec = copy.deepcopy(spec)
        if not any(n.get("__tool_approval_gate__") for n in spec["nodes"]):
            ids = {n["id"] for n in spec["nodes"]}
            gate_id = "_program_approval"
            while gate_id in ids:
                gate_id += "_"
            spec["nodes"].append({"id": gate_id, "handler": "approval_node", "router": "route_approval",
                                  "__tool_approval_gate__": True})
        for node in spec["nodes"]:
            if node.get("__program__") and node.get("handler") == "tool_node":
                node["router"] = "route_tool"
    ctx.graph_spec = spec  # 与装配消费的拓扑同源（局部图不污染 agent 全局）
    _HANDLERS = {
        "planner_node": planner_node, "llm_node": llm_node,
        "tool_node": tool_node, "verify_node": verify_node,
        "fan_node": fan_node,
        "final_node": final_node,
        "start_node": start_node, "llm_call_node": llm_call_node,
        "knowledge_node": knowledge_node, "code_node": code_node,
        "branch_node": branch_node, "answer_node": answer_node,
        "route_planner": route_planner, "route_llm": route_llm,
        "route_tool": route_tool, "route_verify": route_verify,
        "route_fan": route_fan,
        "route_approval": route_approval,
    }
    app.execution_spec = spec
    _HANDLERS["approval_node"] = HumanApprovalNode(task="tool_approval")
    for n in spec["nodes"]:
        # 条件节点（如验证门）按引擎开关跳过
        if n.get("condition") == "verification" and not agent.enable_verification:
            continue
        h = _HANDLERS.get(n["handler"])
        if h is None:
            continue
        # 程序标记节点：包裹以注入 _node_cfg（verify 契约）并施加预算护栏；
        # 默认（手工 graph_spec）节点不带 __program__ → 此处不包裹，运行期零变化。
        if n.get("__program__"):
            h = _wrap_program_node(h, n)
        opts = {k: n[k] for k in ("max_retries", "compress") if k in n}
        app.add_node(n["id"], h, **opts)
        rk = n.get("router")
        if rk and rk in _HANDLERS:
            app.add_router(n["id"], _HANDLERS[rk])
    # branch（IF/ELSE）节点的多条出边不能作为静态边（引擎静态边 {source:单目标}，
    # 第二条即 EdgeConflict）——其出边仅用于构造择一路由器，由 router 动态返回目标。
    # answer 节点是工作流终点：直接路由到 __END__，保留其模板化 final_output，
    # 不连 final_node（否则 final_node 会用 messages[-1] 覆盖 answer 的输出）。
    _branch_ids = {n["id"] for n in spec.get("nodes", [])
                   if n.get("handler") == "branch_node"}
    _answer_ids = {n["id"] for n in spec.get("nodes", [])
                   if n.get("handler") == "answer_node"}
    _skip_static = _branch_ids | _answer_ids
    for e in spec.get("edges", []):
        if e["from"] in _skip_static:
            continue
        app.add_edge(e["from"], e["to"])
    for _bid in _branch_ids:
        case_targets: Dict[str, Optional[str]] = {}
        default_target: Optional[str] = None
        for e in spec.get("edges", []):
            if e["from"] != _bid:
                continue
            _c = e.get("case")
            if _c:
                case_targets[_c] = e["to"]
            else:
                default_target = e["to"]
        _bnode = next(n for n in spec["nodes"] if n["id"] == _bid)
        _dc = _bnode.get("default_case")
        if _dc and default_target is None:
            default_target = case_targets.get(_dc)
        app.add_router(_bid, _branch_router_fn(case_targets, default_target))

    async def _answer_to_end(state: SynapseState) -> str:
        return "__END__"
    for _aid in _answer_ids:
        app.add_router(_aid, _answer_to_end)
    # 程序图可能不含 final_node（其节点都是业务节点），但程序运行需在拓扑尽头收尾
    # （final_node 负责把 messages[-1] 组装成 final_output，直达 __END__ 会让 API reply 为 None）。
    # 默认图已含 final_node；程序图若缺则补一个无路由的终结节点。
    _node_ids = {n["id"] for n in spec.get("nodes", [])}
    _edges_next = {e["from"]: e["to"] for e in spec.get("edges", [])}
    _has_out = set(_edges_next)
    # —— 程序 llm 节点的 tool_calls 分支（对齐默认 loop 能力面，2026-09-06）——
    # 程序 llm 节点可能自发产出 tool_calls（模型自主决策），而声明式拓扑既没有
    # tool_node 也没有路由器：tool_calls 无人执行，content 为空的 assistant 消息
    # 直达 final_node → final_output 空 → reply 为空（实测 mcp-ecosystem-2026-brief，
    # synthesize 产出 783 tok 的 tool_calls 后 reply=None）。为每个 llm 节点配专属
    # 工具执行节点：tool_calls → 执行 → 回本 llm 节点重汇；完成后 done → final_node，
    # 否则走工件边；无出边也收尾到 final_node。
    for _n in spec["nodes"]:
        # 只补**程序节点**（__program__ 标记）：手工 graph_spec 的 llm_node 自带
        # route_llm 语义，重复 add_router 会 SynapseError（实测 falls_back 用例）。
        if _n.get("handler") != "llm_node" or not _n.get("__program__"):
            continue
        _tn = f"_tools_of_{_n['id']}"
        if _tn in _node_ids:
            continue
        app.add_node(_tn, tool_node)

        def _prog_route_llm(state: SynapseState, _back: str = _n["id"],
                            _tn: str = _tn,
                            _next: Optional[str] = _edges_next.get(_n["id"])) -> str:
            if state.tool_calls and not state.done:
                return _tn                      # 有待执行工具调用 → 执行后回本节点
            if state.done or _next is None:
                return "final_node"             # 收尾（含"无出边"的尽头 llm）
            return _next                        # 正常前进：走工件声明的边

        app.add_router(_n["id"], _prog_route_llm)
        def _prog_route_tool_exec(state: SynapseState, _back: str = _n["id"]) -> str:
            # 工具执行期间触发强制收尾（连续无产出）→ 直接终结，不再回 llm 空转
            return "final_node" if state.done else _back
        app.add_router(_tn, _prog_route_tool_exec)
        _node_ids.add(_tn)
        _has_out.add(_tn)
    if "final_node" not in _node_ids:
        app.add_node("final_node", final_node)
        # 尽头节点（无出边且无 router）统一连到 final_node 收尾：直达 __END__ 会
        # 跳过 final_node 的 final_output 组装 → API reply 恒 None。
        for _nid in sorted(_node_ids):
            if _nid not in _has_out:
                app.add_edge(_nid, "final_node")
    app.set_entry_point(
        spec.get("entry_default", "planner_node") if agent.enable_planning
        else spec.get("entry_no_plan", "llm_node"))
    # 状态回滚钩子（2026-09-04）：每节点结束深拷贝存档，供「用户反悔」回退。
    # 钩子签名 (node_name, state)，引擎层 on_node_end 已支持。
    app.add_hook("on_node_end", lambda name, st: _record_rollback_snapshot(agent, name, st))
    # U4: 收集节点闭包引用，供 _parallel_subrun 构建并发子图时复用。
    # 仅全局图更新：局部图（程序运行）的 route_verify 闭包绑定程序 spec，写回
    # agent._node_fns 会让并发默认 loop 的子图误用程序路由（2026-09-11 并发修复）。
    if assign_global:
        agent._node_fns = {
            k: _HANDLERS[k] for k in
            ("llm_node", "tool_node", "verify_node", "final_node",
             "route_llm", "route_tool", "route_verify")
            if k in _HANDLERS
        }
    # 账本与 tracer 都只**读** scratchpad、不再 pop（tracer 改用 emit-once 的
    # _consume，见 synapse_agent/tracer.py）。此前 tracer 会 pop 掉 last_usage /
    # last_tool_call，而路由函数在 end 钩子**之后**执行，导致 route_tool 恒读到空值、
    # U2 verify-then-commit 验证门被静默旁路。现在二者挂载顺序不再有正确性依赖，
    # 仍保持账本在先（token 归因顺序更直观）。
    # 局部图（程序运行）：ledger 直接复用单例——attach 不摘旧图钩子、钩子按图挂载、
    # _starts 以 (thread_id, node) 隔离，并发默认 loop（不同 thread）互不干扰；
    # tracer 必须用克隆体——单例换图 attach 会 detach 旧图、摘掉并发默认 loop 的
    # run 包装（trace 事件静默丢失）。克隆体共享事件缓冲，/api/traces 口径不变。
    agent.ledger.attach(app)
    _tracer = agent.tracer if assign_global else agent.tracer.clone()
    _tracer.attach(app)
    if assign_global:
        agent.app = app
    return app


def _verify_circuit_break(carrier, state: SynapseState) -> str:
    """验证门路由决策（可离线单测）：客观验证失败的重试计数与熔断。

    - 无问题 → llm_node（验证通过，继续）。
    - 有问题且未超 ``max_verifications`` → 注入警告回 llm_node 修正（verify-then-fix）。
    - 默认不限重试；调用方显式设置正数上限时，超限才降级到 final_node。

    ``carrier``：agent（单测/默认 loop）或 NodeContext（图内路由）。程序拓扑查询经
    ``carrier.graph_spec`` 读本图 spec——读 agent 全局会被并发程序 run 污染。
    """
    issue = sp.get(state, "_verify_issue")
    max_verifications = getattr(carrier, "max_verifications", 0)

    def _abort(attempts: int) -> str:
        """降级收尾：明确告知失败原因（不烧满全局步数上限），程序/默认共用。"""
        reason = (
            f"⚠ 工具产出连续 {attempts} 次未通过客观验证（末次问题：{issue}），"
            f"已在验证熔断阈值内降级结束。建议：换用其它工具/参数，或人工确认后重试。"
        )
        sp.set(state, "_verify_exhausted", issue)
        sp.set(state, "_truncated", True)  # 任务级失败信号：验证熔断 = 未达预期
        state.messages.append({"role": "assistant", "content": reason})
        return "final_node"

    # 程序 verify 节点：沿显式拓扑路由（覆盖默认回 llm_node 语义）。
    # - 通过 → 沿后继边前进，无后继则 final_node 收尾；
    # - 未通过且未熔断 → 回炉前驱节点（重试其产出），而非默认 llm_node；
    # - 熔断 → final_node 降级收尾。默认 loop 节点无 _program_current → 走下方原逻辑。
    cur = sp.get(state, "_program_current")
    if cur is not None:
        if not issue:
            return _program_successor(carrier, cur) or "final_node"
        # 工件 on_fail 声明消费（to_graph_spec 已透传）：retry（默认）回前驱重试；
        # abort 直接收尾；recompile 运行期不可做（编译在 agent 层），等同 abort——
        # 校验不过绝不按边继续（否则 verify 门形同虚设：失败也会执行 write_file
        # 之类收尾动作，实测 db-knowledge-report 的风险路径）。
        # _node_cfg 在节点结束后已还原，路由窗口从 graph_spec 查声明。
        _cfg = _program_node_cfg(carrier, cur)
        _on_fail = (_cfg or {}).get("on_fail") or "retry"
        if _on_fail == "retry":
            attempts = sp.get(state, "_verify_attempts", 0)
            if max_verifications <= 0 or attempts <= max_verifications:
                return _program_predecessor(carrier, cur) or "final_node"
        # 显式 abort / recompile / 熔断：降级收尾并附失败原因
        return _abort(sp.get(state, "_verify_attempts", 0))
    if not issue:
        return "llm_node"  # 验证通过：继续（回到 llm 决定下一步或收尾）
    attempts = sp.get(state, "_verify_attempts", 0)
    if max_verifications <= 0 or attempts <= max_verifications:
        return "llm_node"
    # 超过验证熔断阈值：降级收尾（与程序 abort 路径共用 _abort）
    return _abort(attempts)
