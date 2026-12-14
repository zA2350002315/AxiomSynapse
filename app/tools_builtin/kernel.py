"""kernel.py — 内核自省只读工具（仅显式 DAG 内核使能）。

graph_inspect / cost_here / program_inspect 全部只读、零副作用，
数据取自 graph_spec / ledger / 程序池；flat while-loop 框架没有可操作的对应对象。
"""
from __future__ import annotations

from typing import Any, Optional
from contextvars import ContextVar

from app.services.structured import ToolContext
import time
import json
import re
from app.config import get_config
from app.services.state_schema import sp


def _active_state():
    # 懒加载：避免 tools_builtin 初始化期反向触发 graph_runtime 包的循环导入
    from app.graph_runtime.context import active_state
    return active_state()


def graph_inspect(ctx: ToolContext) -> str:
    """查看正在执行的拓扑：当前节点、入口、全部节点与边。"""
    agent = ctx.agent
    if agent is None:
        return "[graph] 无宿主 agent"
    spec = getattr(agent, "graph_spec", None) or {}
    nodes = [n.get("id") for n in spec.get("nodes", [])]
    edges = [f"{e.get('from')}->{e.get('to')}" for e in spec.get("edges", [])]
    cur = "-"
    ledger = getattr(agent, "ledger", None)
    if ledger is not None:
        last = ledger.query(thread_id=ctx.thread_id, limit=1)
        if last:
            cur = last[0].get("node", "-")
    entry = spec.get("entry_default") or spec.get("entry_no_plan") or "-"
    return "\n".join((
        f"当前节点: {cur}",
        f"入口: {entry} · 收尾: final_node",
        f"节点({len(nodes)}): {', '.join(nodes) or '-'}",
        f"边({len(edges)}): {', '.join(edges) or '-'}",
    ))


def cost_here(ctx: ToolContext) -> str:
    """查看本线程成本：累计 token / LLM 轮次 / 工具 / 耗时 / 各节点归因 / 程序交叉点。"""
    agent = ctx.agent
    ledger = getattr(agent, "ledger", None)
    if ledger is None:
        return "[cost] 账本不可用"
    tid = ctx.thread_id
    s = ledger.summarize(tid)
    rows = ledger.query(thread_id=tid, limit=10000)
    by_node: dict = {}
    for r in rows:
        tok = r.get("total_tokens") or 0
        if tok:
            by_node[r["node"]] = by_node.get(r["node"], 0) + tok
    lines = [
        f"本线程累计: token {s['total_tokens']}"
        f"（输出 {s['completion_tokens']}，缓存命中 {s['cache_hit_tokens']}）",
        f"LLM 轮次 {s['llm_rounds']} · 工具 {s['tool_calls']} · 节点事件 {s['node_events']}",
        f"总耗时 {round((s['duration_ms'] or 0)/1000, 1)}s · 告警 {s['mechanism_warns']} · 状态 {s['status']}",
    ]
    if by_node:
        lines.append("各节点 token: " + ", ".join(f"{n}:{t}" for n, t in by_node.items()))
    if rows:
        pid = rows[0].get("program_id")
        if pid and pid not in (tid, "-"):
            try:
                am = ledger.amortize(pid)
                lines.append(
                    f"程序 {pid}: loop≈{am['loop_per_run_est']}/次 · 交叉点 {am['crossover_run']}"
                    + ("（基线为估算）" if am["baseline_estimated"] else ""))
            except Exception:  # noqa: BLE001 - 只读自省，摊销失败不影响主输出
                pass
    return "\n".join(lines)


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


# ============================================================================
# 写类内核工具：有界、留痕、可回滚，默认仅在程序运行场景放开
# ============================================================================
_WRITE_LOG_KEY = "_kernel_write_log"
_MAX_RULES = 10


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


def graph_goto(ctx: ToolContext, node: str) -> str:
    """下一路由一次性跳转到指定的现有节点（确定性改路，权威校验在引擎 _route）。"""
    state = _active_state()
    if state is None:
        return "[goto] 无运行态"
    if not _write_allowed(state):
        return "[goto] 已门控：写类工具默认仅程序场景放开（program.allow_kernel_write_tools 可显式开启）"
    spec = getattr(ctx.agent, "graph_spec", None) or {}
    valid = {n.get("id") for n in spec.get("nodes", [])} | {"final_node"}
    if valid and node not in valid:
        return f"[goto] 节点 {node} 不在当前拓扑：{sorted(x for x in valid if x)}"
    state.scratchpad["_force_next"] = node
    _audit(state, "graph_goto", node)
    return f"已安排：下一路由一次性跳转到 {node}"


def graph_add_correction(ctx: ToolContext, at: str, to: str, times: int = 1) -> str:
    """在节点 at 处改走现有节点 to，生效 times 次（1~5）；规则总数有上限。"""
    state = _active_state()
    if state is None:
        return "[correction] 无运行态"
    if not _write_allowed(state):
        return "[correction] 已门控：默认仅程序场景放开"
    t = max(1, min(int(times), 5))
    rules = sp.setdefault(state, "_route_overrides", [])
    if len(rules) >= _MAX_RULES:
        return f"[correction] 规则数已达上限 {_MAX_RULES}，请先清理"
    rules.append({"at": at, "to": to, "times": t})
    _audit(state, "graph_add_correction", f"{at}->{to} x{t}")
    return f"已加纠错：在 {at} 改走 {to}（生效 {t} 次），现共 {len(rules)} 条"


async def materialize_now(ctx: ToolContext) -> str:
    """把当前任务立即编译并登记为程序（复用 produce_program 正门，不等自动判定）。"""
    state = _active_state()
    if state is None:
        return "[materialize] 无运行态"
    if not _write_allowed(state):
        return "[materialize] 已门控：默认仅程序场景放开"
    task = ""
    for m in state.messages:
        if m.get("role") == "user":
            task = str(m.get("content") or "")
            break
    if not task:
        return "[materialize] 未找到任务文本"
    try:
        out = await ctx.agent.produce_program(task, register=True)
    except Exception as exc:  # noqa: BLE001 - 编译失败可读返回，交由模型决策
        return f"[materialize] 编译失败：{type(exc).__name__}: {str(exc)[:200]}"
    pid = out.get("_registered_as") or out.get("id")
    _audit(state, "materialize_now", pid)
    return f"已编译并登记程序 {pid} v{out.get('version')} · 节点 {len(out.get('nodes', []))}"


def restore_to(ctx: ToolContext, snapshot_id: str) -> str:
    """把指定文件快照还原到目标路径；先存当前 state 撤销点（可回滚）。

    仅还原文件（快照 meta 无 step 对齐信息）；图状态整体回滚请在轮次边界走
    rollback_thread，避免在运行中静默替换活动 state。
    """
    state = _active_state()
    if state is None:
        return "[restore] 无运行态"
    if not _write_allowed(state):
        return "[restore] 已门控：默认仅程序场景放开"
    from app.memory.file_snapshot import list_snapshots, restore_snapshot
    snaps = list_snapshots(state.thread_id)
    if not any(s.get("id") == snapshot_id for s in snaps):
        avail = ", ".join(s.get("id", "") for s in snaps[:5]) or "-"
        return f"[restore] 未找到快照 {snapshot_id}（最近: {avail}）"
    try:  # 撤销点：保留当前 state 深拷贝，便于回滚本次还原
        sp.set(state, "_restore_undo", state.model_copy(deep=True))
    except Exception:  # noqa: BLE001
        pass
    r = restore_snapshot(snapshot_id)
    if not r.get("ok"):
        return f"[restore] 文件还原失败：{r.get('error')}"
    _audit(state, "restore_to", snapshot_id)
    return f"已还原文件快照 {snapshot_id} → {r.get('target')}"


# ============================================================================
# 结构化状态通道 + 预算（state_get/state_diff/budget_status 只读，state_set 同门控写）
# ============================================================================
_READ_CHANNELS = {
    "step_count", "max_steps", "done", "plan", "plan_incomplete", "tools_used",
    "skills_used", "used_memories", "total_tokens", "input_tokens",
    "generated_images", "error", "next_node",
}
_STATE_CH_PREFIX = "_state_ch_"


def state_get(ctx: ToolContext, key: str) -> str:
    """读取指定状态通道：核心字段白名单或 state_set 写入的工作通道。"""
    state = _active_state()
    if state is None:
        return "[state] 无运行态"
    val = None
    if key in _READ_CHANNELS:
        val = getattr(state, key, None)
    elif f"{_STATE_CH_PREFIX}{key}" in state.scratchpad:
        val = state.scratchpad[f"{_STATE_CH_PREFIX}{key}"]
    elif key in state.scratchpad:
        val = state.scratchpad[key]
    else:
        return f"[state] 无通道 {key}（可读核心字段: {sorted(_READ_CHANNELS)}）"
    blob = json.dumps(val, ensure_ascii=False, default=str)
    return f"{key} = {blob[:800]}"


def state_set(ctx: ToolContext, key: str, value: Any) -> str:
    """写入有界工作通道（不覆盖引擎核心字段）；键名受限、值体积有上限。"""
    state = _active_state()
    if state is None:
        return "[state] 无运行态"
    if not _write_allowed(state):
        return "[state] 已门控：写类工具默认仅程序场景放开"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,31}", str(key)):
        return "[state] 非法键名：需字母/下划线开头、≤32 位"
    blob = json.dumps(value, ensure_ascii=False, default=str)
    if len(blob) > 2000:
        return "[state] 值过大（上限 2000 字符），请精简"
    state.scratchpad[f"{_STATE_CH_PREFIX}{key}"] = value
    _audit(state, "state_set", f"{key}={blob[:60]}")
    return f"已写入工作通道 {key}（{len(blob)} 字符），用 state_get 回读"


def state_diff(ctx: ToolContext) -> str:
    """对比当前与上一节点结束时的状态：步数/token/新增工具/计划勾减/新增图片。"""
    state = _active_state()
    if state is None:
        return "[diff] 无运行态"
    hist = (getattr(ctx.agent, "_rollback_history", {}) or {}).get(
        state.thread_id, [])
    if not hist:
        return "[diff] 暂无基线（尚未完成任何节点）"
    prev = hist[-1]["state"]
    lines = [f"相对上一节点 {hist[-1]['node']} 的变化:"]
    lines.append(f"步数: {prev.step_count} -> {state.step_count}")
    lines.append(f"累计 token: {prev.total_tokens} -> {state.total_tokens}")
    new_tools = [t for t in state.tools_used if t not in prev.tools_used]
    if new_tools:
        lines.append(f"新增工具: {', '.join(new_tools)}")
    new_imgs = [i for i in state.generated_images if i not in prev.generated_images]
    if new_imgs:
        lines.append(f"新增图片: {len(new_imgs)} 张")
    prev_done = sum(1 for s in prev.plan if isinstance(s, dict) and s.get("done"))
    now_done = sum(1 for s in state.plan if isinstance(s, dict) and s.get("done"))
    if now_done != prev_done:
        lines.append(f"计划完成: {prev_done} -> {now_done} / {len(state.plan)}")
    if len(lines) == 1:
        lines.append("（关键通道无变化）")
    return "\n".join(lines)


def budget_status(ctx: ToolContext) -> str:
    """查看预算余量：程序场景对声明预算（token/步数/时限），否则对引擎默认步数上限。"""
    state = _active_state()
    if state is None:
        return "[budget] 无运行态"
    ledger = getattr(ctx.agent, "ledger", None)
    s = ledger.summarize(state.thread_id) if ledger is not None else {}
    pid = sp.get(state, "_program_id")
    used_tok = s.get("total_tokens", state.total_tokens)
    used_steps = state.step_count
    if pid and pid != state.thread_id:
        art = (getattr(ctx.agent, "_programs", {}) or {}).get(pid)
        b = art.budget if art is not None else None
        max_tok = getattr(b, "max_tokens", 0) or 0
        max_steps = getattr(b, "max_steps", 0) or state.max_steps
        deadline = getattr(b, "deadline_s", 0) or 0
        lines = [f"程序 {pid} 预算状态:"]
        lines.append(
            f"步数 {used_steps}/{max_steps}"
            + (f"（剩 {max_steps-used_steps}）" if max_steps else "（不封顶）"))
        lines.append(
            f"token {used_tok}/{max_tok}"
            + (f"（{round(100*used_tok/max_tok,1)}%）" if max_tok else "（不封顶）"))
        if deadline:
            lines.append(f"时限上限 {deadline}s")
        return "\n".join(lines)
    return (f"引擎默认预算: 步数 {used_steps}/{state.max_steps}"
            f"（剩 {max(0, state.max_steps-used_steps)}）· token {used_tok}（程序未声明预算）")


# ============================================================================
# 程序组合：program_call —— 把已编译程序当子过程调用（隔离子线程，防重入/递归环）
# ============================================================================
_MAX_CALL_DEPTH = 3
_CALL_CHAIN = ContextVar("program_call_chain", default=())


async def program_call(ctx: ToolContext, program_id: str, input: str = "",
                       arguments: Optional[dict] = None) -> str:
    """调用可用程序；arguments 按 program_inspect 的 input_schema 传本次参数。

    返回本次结果、验收范围和恢复线程；pending/failed 不能视为任务完成。
    """
    import asyncio
    import uuid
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
        # Child cleanup resets its context variables; a separate task preserves the parent context.
        res = await asyncio.create_task(ctx.agent.run_program(
            program_id, child, input, model=ctx.agent._active_model() if hasattr(ctx.agent, "_active_model") else ctx.model,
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
