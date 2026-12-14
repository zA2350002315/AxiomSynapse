"""graph_runtime/program_bridge.py — 程序图桥接与预算护栏。

包含：
- 程序预算护栏（token/deadline）
- 程序图拓扑查询（前驱/后继/节点配置/数据源）
- 审批目标解析（程序感知）
- 程序节点包裹器（注入 _node_cfg + 预算护栏 + token 累加）
"""
from __future__ import annotations

import logging
from app.services.state_schema import sp
import time
from typing import Any, Dict, List, Optional

from synapse_agent import SynapseState
from synapse_agent.keys import LAST_USAGE_KEY

logger = logging.getLogger("synapse_agent.graph_runtime.program_bridge")


def trigger_program_budget(state: SynapseState, kind: str) -> None:
    """程序预算护栏命中：置 _budget_hit，交由 route_llm 收尾。"""
    sp.set(state, "_budget_hit", True)
    sp.set(state, "_budget_kind", kind)
    logger.warning("[program-budget:%s] 命中程序预算上限（%s），终止",
                   state.thread_id[-8:], kind)


def program_predecessor(carrier, nid) -> Optional[str]:
    """从 graph_spec 边里找指向 ``nid`` 的边起点（程序 verify 的前驱节点 id）。

    ``carrier``：持有 ``graph_spec`` 的对象——默认 loop 传 agent，局部图（程序
    运行）传 NodeContext（ctx.graph_spec 即本图拓扑）。2026-09-11 并发修复：
    路由必须读本图 spec，读 agent 全局会被并发会话的程序拓扑/默认拓扑交错污染。
    """
    if not nid:
        return None
    spec = getattr(carrier, "graph_spec", None) or {}
    for e in spec.get("edges", []) or []:
        if isinstance(e, dict) and e.get("to") == nid:
            return e.get("from")
    return None


def program_successor(carrier, nid) -> Optional[str]:
    """从 graph_spec 边里找 ``nid`` 出发的后继节点 id（carrier 见 predecessor）。"""
    if not nid:
        return None
    spec = getattr(carrier, "graph_spec", None) or {}
    for e in spec.get("edges", []) or []:
        if isinstance(e, dict) and e.get("from") == nid:
            return e.get("to")
    return None


def program_route_or(carrier, state, fallback) -> Optional[str]:
    """程序运行期路由：沿程序边找当前节点的后继；无后继则 fallback。"""
    cur = sp.get(state, "_program_current")
    if cur is None:
        return None
    nxt = program_successor(carrier, cur)
    return nxt if nxt is not None else fallback


def program_node_cfg(carrier, nid) -> Optional[Dict[str, Any]]:
    """按节点 id 取程序图 spec 配置（carrier 见 predecessor）。"""
    if not nid:
        return None
    spec = getattr(carrier, "graph_spec", None) or {}
    for n in spec.get("nodes", []) or []:
        if isinstance(n, dict) and n.get("id") == nid:
            return n
    return None


def program_data_sources(carrier, nid) -> List[str]:
    """llm 节点的数据源上游节点集合（程序数据流）。

    verify/approval 是"门"不是"源"（不产数据），遇到时上溯其前驱（一层）。
    """
    if not nid:
        return []
    spec = getattr(carrier, "graph_spec", None) or {}
    edges = spec.get("edges", []) or []
    nodes = {n.get("id"): n for n in spec.get("nodes", []) or [] if isinstance(n, dict)}
    out: List[str] = []
    seen: set = set()

    def _resolve(x):
        if not x or x in seen:
            return
        seen.add(x)
        h = str((nodes.get(x) or {}).get("handler") or "")
        if "verify" in h or "approval" in h:
            for e in edges:
                if isinstance(e, dict) and e.get("to") == x:
                    _resolve(e.get("from"))
            return
        out.append(x)

    for e in edges:
        if isinstance(e, dict) and e.get("to") == nid:
            _resolve(e.get("from"))
    return out


def approval_target(carrier, state) -> str:
    """审批挂起目标（程序感知）：程序图可能不含 approval_node 节点。

    默认/手工图恒有 approval_node；程序图只有工件显式声明 kind=hitl 才有。
    缺失时 fail-closed：置 error 走 final_node 降级收尾。
    ``carrier`` 见 program_predecessor（agent 或 ctx）。
    """
    spec = getattr(carrier, "graph_spec", None) or {}
    _nodes = [n for n in spec.get("nodes", []) or [] if isinstance(n, dict)]
    for node in _nodes:
        if node.get("__tool_approval_gate__"):
            return str(node["id"])
    if "approval_node" in {n.get("id") for n in _nodes}:
        return "approval_node"
    for n in _nodes:
        if "approval" in str(n.get("handler") or ""):
            return str(n.get("id") or "approval_node")
    if not any(n.get("__program__") for n in _nodes):
        return "approval_node"
    state.error = ("该程序图未声明 hitl 节点，无法挂起审批写类工具（fail-closed）——"
                   "请在工件中为含写类工具的程序声明 kind=hitl 节点，或调整 HITL 模式")
    return "final_node"


def wrap_program_node(h, node_cfg: Dict[str, Any]):
    """程序标记节点的统一包裹（仅程序运行期生效，默认节点零影响）。

    - 注入 sp.get(state, "_node_cfg")：供 verify 节点读取 condition 契约；
    - 对 llm 节点施加 token / 超时预算护栏；
    - 调用后累加 token（emit-once，避免双记）。
    """

    async def _w(state: SynapseState):
        pb = sp.get(state, "_program_budget")
        if pb:
            if pb.get("max_tokens") and sp.get(state, "_program_tokens", 0) >= pb["max_tokens"]:
                trigger_program_budget(state, "token")
                return state
            if pb.get("deadline_s"):
                dl = sp.get(state, "_program_deadline")
                if dl and time.monotonic() > dl:
                    trigger_program_budget(state, "deadline")
                    return state
        prev = sp.get(state, "_node_cfg")
        sp.set(state, "_program_current", node_cfg.get("id"))
        sp.set(state, "_node_cfg", node_cfg)
        _prev_usage_ref = sp.get(state, LAST_USAGE_KEY)
        try:
            out = await h(state)
        finally:
            sp.set(state, "_node_cfg", prev)
        nid = node_cfg.get("id")
        if nid is not None:
            try:
                _no = sp.setdefault(state, "_node_out", {})
                _no[nid] = (state.messages[-1].get("content", "") if state.messages else "")
                if node_cfg.get("handler") == "tool_node" and state.tool_calls_log:
                    from app.program.lifecycle import recorded_tool_output
                    from app.graph_runtime import variables
                    value = recorded_tool_output(state, state.tool_calls_log[-1])
                    if value is not None:
                        variables.set_outputs(state, nid, {"output": value})
            except Exception:  # noqa: BLE001
                pass
        if pb and pb.get("max_tokens"):
            _cur_usage_ref = sp.get(state, LAST_USAGE_KEY)
            if _cur_usage_ref is not None and _cur_usage_ref is not _prev_usage_ref:
                sp.set(state, "_program_tokens", (
                    sp.get(state, "_program_tokens", 0)
                    + int(_cur_usage_ref.get("total_tokens", 0) or 0)))
        return out

    return _w
