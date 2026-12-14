"""graph_runtime.py — 状态-突触图装配（从 agent_engine.py 解耦）。"""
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
    verify_node as _verify_node_impl,
    route_verify as _route_verify_impl,
    route_approval as _route_approval_impl,
    route_llm as _route_llm_impl,
    route_tool as _route_tool_impl,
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

FORCE_APPROVE = {"a2a_delegate"}

_tool_lock_metrics: dict = {}

def _answer_quality_gate(state, cleaned):
    """包装：使用本模块的 _QUALITY_NUDGE_LIMIT（支持 monkeypatch）。"""
    return _answer_quality_gate_impl(state, cleaned, quality_nudge_limit=_QUALITY_NUDGE_LIMIT)

_A2A_DLG_RE = re.compile(r"\[a2a-dlg:([A-Za-z0-9_-]+)\]")

_TOOL_CACHE_NO = {
    "shell", "code_exec", "powershell",  # 任意执行（同参数也可能不同结果）
    "subagent",                          # 子代理委派
    "remember",                          # 写记忆
    "run_skill_script",                  # 技能脚本执行
}

_EXPLORE_TOOLS = {
    "grep", "glob", "read_file",
    "grep_code", "read_text_file", "read_file_lines", "read_tool_output",
    "list_directory", "search_files", "directory_tree", "glob_files",
}

def _node_timeout() -> float:
    return float(get_config().graph.node_timeout)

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

from app.memory import session_io
from app.services.injection import apply_injections
from app.memory.store import TRUSTED_SOURCES
from app.services import artifacts# 产物登记册：图片/文件落盘采集
from app.tools_builtin import (
    REFUSAL_NUDGE,
    HALLUCINATION_NUDGE_HARD,
    build_system_prompt,
    _asserts_specifics, _is_refusal, _session_used_tools, _last_user_text,
    _offload_tool_output, _extract_citable_tokens,
    _PATH_PAT, _CITE_URL,
)
from app.services.tool_args import parse_tool_args, validate_and_coerce

def _record_rollback_snapshot(agent, node_name: str, state: "SynapseState") -> None:
    """on_node_end 钩子：每节点结束深拷贝存档到 agent._rollback_history，供回滚用。"""
    try:
        hist = agent._rollback_history.setdefault(state.thread_id, [])
        preview = ""
        for m in reversed(state.messages):
            if m.get("role") == "assistant" and m.get("content"):
                preview = str(m["content"])[:80]
                break
            if m.get("role") == "tool" and m.get("content"):
                preview = f"[tool:{m.get('name', '?')}] " + str(m["content"])[:80]
                break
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

def build_graph(agent, *, spec: Optional[Dict[str, Any]] = None,
                assign_global: bool = True) -> "SynapseGraph":
    """装配图。返回构建出的 SynapseGraph。"""
    app = SynapseGraph(state_schema=SynapseState,
                       checkpoint_saver=agent._step_saver)

    ctx = NodeContext.from_agent(agent)
    if assign_global:
        agent._node_ctx = ctx

    def _mark_plan_step(state: SynapseState, tool_name: str, has_output: bool = True) -> None:
        """工具执行 → 步骤打勾。"""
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
        "llm_node": llm_node,
        "tool_node": tool_node, "verify_node": verify_node,
        "final_node": final_node,
        "start_node": start_node, "llm_call_node": llm_call_node,
        "knowledge_node": knowledge_node, "code_node": code_node,
        "branch_node": branch_node, "answer_node": answer_node,
        "route_llm": route_llm,
        "route_tool": route_tool, "route_verify": route_verify,
        "route_approval": route_approval,
    }
    app.execution_spec = spec
    _HANDLERS["approval_node"] = HumanApprovalNode(task="tool_approval")
    for n in spec["nodes"]:
        if n.get("condition") == "verification" and not agent.enable_verification:
            continue
        h = _HANDLERS.get(n["handler"])
        if h is None:
            continue
        if n.get("__program__"):
            h = _wrap_program_node(h, n)
        opts = {k: n[k] for k in ("max_retries", "compress") if k in n}
        app.add_node(n["id"], h, **opts)
        rk = n.get("router")
        if rk and rk in _HANDLERS:
            app.add_router(n["id"], _HANDLERS[rk])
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
    _node_ids = {n["id"] for n in spec.get("nodes", [])}
    _edges_next = {e["from"]: e["to"] for e in spec.get("edges", [])}
    _has_out = set(_edges_next)
    for _n in spec["nodes"]:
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
            return "final_node" if state.done else _back
        app.add_router(_tn, _prog_route_tool_exec)
        _node_ids.add(_tn)
        _has_out.add(_tn)
    if "final_node" not in _node_ids:
        app.add_node("final_node", final_node)
        for _nid in sorted(_node_ids):
            if _nid not in _has_out:
                app.add_edge(_nid, "final_node")
    _entry = spec.get("entry_default") or spec.get("entry_no_plan") or "llm_node"
    if _entry == "planner_node":
        _entry = "llm_node"
    app.set_entry_point(_entry)
    app.add_hook("on_node_end", lambda name, st: _record_rollback_snapshot(agent, name, st))
    if assign_global:
        agent._node_fns = {
            k: _HANDLERS[k] for k in
            ("llm_node", "tool_node", "verify_node", "final_node",
             "route_llm", "route_tool", "route_verify")
            if k in _HANDLERS
        }
    agent.ledger.attach(app)
    _tracer = agent.tracer if assign_global else agent.tracer.clone()
    _tracer.attach(app)
    if assign_global:
        agent.app = app
    return app

def _verify_circuit_break(carrier, state: SynapseState) -> str:
    """验证门路由决策（可离线单测）：客观验证失败的重试计数与熔断。"""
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

    cur = sp.get(state, "_program_current")
    if cur is not None:
        if not issue:
            return _program_successor(carrier, cur) or "final_node"
        _cfg = _program_node_cfg(carrier, cur)
        _on_fail = (_cfg or {}).get("on_fail") or "retry"
        if _on_fail == "retry":
            attempts = sp.get(state, "_verify_attempts", 0)
            if max_verifications <= 0 or attempts <= max_verifications:
                return _program_predecessor(carrier, cur) or "final_node"
        return _abort(sp.get(state, "_verify_attempts", 0))
    if not issue:
        return "llm_node"  # 验证通过：继续（回到 llm 决定下一步或收尾）
    attempts = sp.get(state, "_verify_attempts", 0)
    if max_verifications <= 0 or attempts <= max_verifications:
        return "llm_node"
    return _abort(attempts)
