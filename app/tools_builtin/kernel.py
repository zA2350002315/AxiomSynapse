"""kernel.py — 内核自省只读工具（仅显式 DAG 内核使能）。

graph_inspect / cost_here / program_inspect 全部只读、零副作用，
数据取自 graph_spec / ledger / 程序池；flat while-loop 框架没有可操作的对应对象。
"""
from __future__ import annotations

from typing import Any

from app.structured import ToolContext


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
            lines.append(
                f"- {it['id']} v{it['version']} · 节点 {it['nodes']} · "
                f"验收 {'有' if it['has_acceptance'] else '无'} · "
                f"可路由 {'是' if it['routed'] else '否'} · "
                f"关键词 {','.join(it['match_keywords']) or '-'}")
        return "\n".join(lines)
    art = pool.get(program_id)
    if art is None:
        return f"[program] 未找到 {program_id}"
    m = art.match
    lines = [
        f"{art.id} v{art.version}",
        f"匹配: 关键词 {','.join(m.keywords) if m else '-'} · 正则 {m.regex if m else '-'}",
        f"验收: 测试 {len(art.acceptance.tests)} 个 · pass_n {art.acceptance.pass_n}",
        f"预算: token {art.budget.max_tokens} · 步数 {art.budget.max_steps} · 时限 {art.budget.deadline_s}s",
        f"节点({len(art.nodes)}):",
    ]
    for n in art.nodes:
        detail = n.tool or n.prompt or n.condition or ""
        lines.append(f"  - {n.id} [{n.kind}] {str(detail)[:60]}")
    lines.append("边: " + (", ".join(f"{a}->{b}" for a, b in art.edges) or "-"))
    return "\n".join(lines)
