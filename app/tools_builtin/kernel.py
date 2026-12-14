"""kernel.py — 程序池自省与程序组合原语（program_inspect / program_call）。"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from contextvars import ContextVar
from typing import Optional

from app.config import get_config
from app.services.state_schema import sp
from app.services.structured import ToolContext

_WRITE_LOG_KEY = "_kernel_write_log"
_MAX_CALL_DEPTH = 3
_CALL_CHAIN = ContextVar("program_call_chain", default=())

def _active_state():
    from app.graph_runtime.context import active_state
    return active_state()

def _write_allowed(state) -> bool:
    pid = sp.get(state, "_program_id")
    in_program = bool(pid) and pid != state.thread_id
    return in_program or bool(get_config().program.allow_kernel_write_tools)

def _audit(state, tool, detail) -> None:
    log = sp.setdefault(state, _WRITE_LOG_KEY, [])
    log.append({"tool": tool, "detail": str(detail)[:120],
                "ts": time.strftime("%H:%M:%S")})
    if len(log) > 50:
        del log[:len(log) - 50]

def program_inspect(ctx: ToolContext, program_id: str = "") -> str:
    """查看程序池：不带 id 列全部摘要；带 id 展开节点/边/匹配/验收/预算。"""
    agent = ctx.agent
    pool = getattr(agent, "_programs", {}) or {}
    if not program_id:
        items = getattr(agent, "list_programs", lambda: [])()
        if not items:
            return "[program] 当前无已注册程序"
        lines = [f"已注册程序 {len(items)} 个:"]
        for it in items:
            business = it["feedback"]["business"]
            evidence = (f"业务验收 {business['success_rate']:.0%}"
                        if business["sample_sufficient"] else
                        f"业务样本不足 {business['runs']}/5")
            structure = it["feedback"]["structure"]
            if structure["runs"]:
                evidence += (f" · 结构可用 {structure['success_rate']:.0%}"
                             if structure["sample_sufficient"] else
                             f" · 结构样本 {structure['runs']}/5")
            lines.append(
                f"- {it['id']} v{it['version']} · 节点 {it['nodes']} · "
                f"能力 {it['capability']} · {evidence} · "
                f"可路由 {'是' if it['routed'] else '否'}")
        return "\n".join(lines)
    art = pool.get(program_id)
    if art is None:
        return f"[program] 未找到 {program_id}"
    summary = next((item for item in agent.list_programs()
                    if item["id"] == program_id), {})
    feedback = summary.get("feedback", {})
    business = feedback.get("business", {})
    structure = feedback.get("structure", {})
    evidence = (f"业务通过率 {business['success_rate']:.0%}"
                if business.get("sample_sufficient") else
                f"业务样本不足（{business.get('runs', 0)}/5）")
    if structure.get("runs"):
        evidence += (f"；结构可用率 {structure['success_rate']:.0%}"
                     if structure.get("sample_sufficient") else
                     f"；结构样本 {structure['runs']}/5（不代表业务正确）")
    m = art.match
    lines = [
        f"{art.id} v{art.version}",
        f"能力: {summary.get('capability') or art.task.get('description', '')}",
        "前置条件: " + ("; ".join(summary.get("preconditions", [])) or "无额外条件"),
        f"任务: {art.task.get('description', '')}",
        "输入: " + json.dumps(art.input_schema, ensure_ascii=False),
        "产出: " + ("; ".join(summary.get("outputs", [])) or "未声明"),
        "副作用: " + ("; ".join(summary.get("side_effects", [])) or "未发现非只读节点"),
        "动态反馈: " + evidence,
        f"匹配: 关键词 {','.join(m.keywords) if m else '-'} · 正则 {m.regex if m else '-'}",
        "验收: " + json.dumps(art.acceptance.model_dump(), ensure_ascii=False),
        f"预算: token {art.budget.max_tokens} · 步数 {art.budget.max_steps} · 时限 {art.budget.deadline_s}s",
        f"节点({len(art.nodes)}):",
    ]
    for n in art.nodes:
        detail = n.tool or n.prompt or n.condition or ""
        lines.append(f"  - {n.id} [{n.kind}] {str(detail)[:60]}")
    lines.append("边: " + (", ".join("->".join(edge) for edge in art.edges) or "-"))
    return "\n".join(lines)

async def program_call(ctx: ToolContext, program_id: str, input: str = "",
                       arguments: Optional[dict] = None) -> str:
    """调用可用程序；arguments 按 program_inspect 的 input_schema 传本次参数。"""
    from synapse_agent.tools import tool_error
    state = _active_state()
    if state is None:
        return tool_error("program_unavailable", "无运行态")
    waiting = sp.get(state, "_program_child_wait")
    if waiting and waiting.get("program_id") == program_id:
        if "result" not in waiting:
            return tool_error("program_pending", "子程序等待审批", thread_id=waiting["thread_id"])
        child, res = waiting["thread_id"], waiting["result"]
        sp.pop(state, "_program_child_wait", None)
        return _program_call_result(state, program_id, child, res)
    programs = getattr(ctx.agent, "_programs", {}) or {}
    if program_id not in programs:
        return tool_error("program_unavailable", f"程序 {program_id} 未注册", next_action="继续主循环选择其它工具")
    art = programs[program_id]
    auto_usable = (
        art.provenance.compiled_by == "auto"
        and bool(art.provenance.run_verified)
        and not art.provenance.invalid_reason
    )
    if (program_id not in getattr(ctx.agent, "_routable_programs", set())
            and not auto_usable
            and not sp.get(state, "_program_artifact") and not _write_allowed(state)):
        return tool_error("program_unavailable", "程序未启用或未通过验收", next_action="继续主循环完成任务并验收")
    chain = list(_CALL_CHAIN.get() or sp.get(state, "_program_call_chain") or [])
    current = sp.get(state, "_program_id")
    if current and current not in chain:
        chain.append(current)
    if program_id in chain or len(chain) >= _MAX_CALL_DEPTH:
        return tool_error("program_recursion", "程序调用出现递归环或超过嵌套深度", next_action="改用其它工具")
    if not input:
        from app.graph_runtime.variables import sys_query
        input = sys_query(state)
    if not input:
        return tool_error("invalid_params", "缺少本次任务 input")
    if art.input_schema and arguments is None:
        return tool_error("invalid_params", "参数化程序必须显式提供本次 arguments；先用 program_inspect 查看输入")
    if not art.input_schema and art.provenance.source_task and input.strip() != art.provenance.source_task.strip():
        return tool_error("program_not_applicable", "固定程序仅验证过原任务，不能用于不同要求", next_action="继续主循环处理本次任务")
    child = f"{state.thread_id}:sub:program-{uuid.uuid4().hex}"
    token = _CALL_CHAIN.set(tuple(chain + [program_id]))
    try:
        res = await asyncio.create_task(ctx.agent.run_program(
            program_id, child, input,
            model=ctx.agent._active_model() if hasattr(ctx.agent, "_active_model") else ctx.model,
            arguments=arguments))
    except Exception as exc:
        return tool_error("program_failed", f"子程序异常：{type(exc).__name__}: {exc}",
                          thread_id=child, next_action="检查子线程记录与副作用，再决定恢复或改用其它工具")
    finally:
        _CALL_CHAIN.reset(token)
    if res.get("pending"):
        sp.set(state, "_program_child_wait", {"program_id": program_id, "thread_id": child,
                                             "pending": res})
    return _program_call_result(state, program_id, child, res)

def _program_call_result(state, program_id: str, child: str, res: dict) -> str:
    from synapse_agent.tools import tool_error
    _audit(state, "program_call", program_id)
    info = res.get("program") or {}
    status = "pending" if res.get("pending") else "failed" if res.get("error") else "completed"
    payload = {"program_id": program_id, "version": info.get("version"), "thread_id": child,
               "status": status, "reply": res.get("reply", ""), "acceptance": info.get("acceptance"),
               "execution": res.get("execution"), "step_count": res.get("step_count"),
               "total_tokens": res.get("total_tokens"),
               "next_action": ("在父会话完成本次子程序审批，勿重复调用" if status == "pending" else
                               "检查本次结果与任务要求；结构检查通过不等于任务已完成")}
    if status == "failed":
        payload["next_action"] = "检查失败原因和已执行步骤；修正输入或改用其它工具，不要盲目重放副作用"
        return tool_error("program_failed", str(res["error"]), **payload)
    if status == "pending":
        return tool_error("program_pending", "子程序尚未完成，等待审批或恢复", **payload)
    return json.dumps(payload, ensure_ascii=False)
