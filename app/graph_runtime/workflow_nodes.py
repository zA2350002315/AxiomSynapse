"""graph_runtime/workflow_nodes.py — Dify 风格通用工作流节点（纯增量）。"""
from __future__ import annotations

import asyncio
import operator
from typing import Any, Dict, List, Optional

from synapse_agent import SynapseState
from synapse_agent.keys import LAST_USAGE_KEY, NODE_DETAIL_KEY
from app.services.state_schema import sp
from app.config import get_config
from app.graph_runtime.context import NodeContext
from app.graph_runtime import variables

_BRANCH_CHOICE_KEY = "_branch_choice"

def _cfg(state: SynapseState) -> Dict[str, Any]:
    return sp.get(state, "_node_cfg") or {}

def _as_str(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    try:
        import json
        return json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(v)

async def start_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    cfg = _cfg(state)
    variables.set_outputs(state, cfg.get("id", "start"), {
        "query": variables.sys_query(state),
    })
    return state

async def llm_call_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    cfg = _cfg(state)
    nid = cfg.get("id")
    msgs: List[Dict[str, str]] = []
    system = _as_str(variables.render(cfg.get("system") or "", state)).strip()
    if system:
        msgs.append({"role": "system", "content": system})
    prompt = _as_str(variables.render(cfg.get("prompt") or "", state))
    msgs.append({"role": "user", "content": prompt})
    max_tokens = int(cfg.get("max_tokens") or 1024)
    tier = cfg.get("tier")
    model = None
    if tier:
        try:
            from app.config.models import model_for_tier
            model = model_for_tier(str(tier))
        except Exception:  # noqa: BLE001 - tier 解析失败安全回退主模型
            model = None
    model = model or ctx._active_model()
    r = await ctx.router.chat(msgs, model=model, max_tokens=max_tokens)
    text = r.content or ""
    if nid == "generate_app" and text.strip().startswith("```"):
        import re as _re
        _m = _re.match(r"^\s*```(?:html|app|htm)?\s*\r?\n([\s\S]*?)\r?\n```\s*$", text.strip(), _re.IGNORECASE)
        if _m and _m.group(1).strip():
            text = _m.group(1).strip()
    if r.usage:
        sp.set(state, LAST_USAGE_KEY, r.usage)
    state.messages.append({"role": "assistant", "content": text})
    variables.set_outputs(state, nid, {"text": text, "output": text})
    sp.set(state, NODE_DETAIL_KEY, {"type": "llm_call", "model": model, "tier": tier, "chars": len(text)})
    return state

async def knowledge_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    cfg = _cfg(state)
    nid = cfg.get("id")
    note = "knowledge 节点已废弃（RAG 知识库模块已精简移除）"
    variables.set_outputs(state, nid, {"result": [], "contexts": [], "text": "", "note": note})
    sp.set(state, NODE_DETAIL_KEY, {"type": "knowledge", "hits": 0, "note": note})
    return state

async def code_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    cfg = _cfg(state)
    nid = cfg.get("id")
    err = "code 节点已废弃（工作流代码节点已精简移除，请改用 shell 工具）"
    variables.set_outputs(state, nid, {"result": None, "error": err})
    sp.set(state, NODE_DETAIL_KEY, {"type": "code", "error": err})
    return state

_COND_OPS = {
    "eq": operator.eq, "neq": operator.ne,
    "contains": lambda a, b: _as_str(b) in _as_str(a),
    "not_contains": lambda a, b: _as_str(b) not in _as_str(a),
    "gt": lambda a, b: _num(a) > _num(b),
    "lt": lambda a, b: _num(a) < _num(b),
    "empty": lambda a, b=None: not _as_str(a).strip(),
    "not_empty": lambda a, b=None: bool(_as_str(a).strip()),
}

def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0

def _match_one(cond: Dict[str, Any], state: SynapseState) -> bool:
    left = variables.render(cond.get("left"), state)
    right = variables.render(cond.get("right"), state)
    opfn = _COND_OPS.get(cond.get("op") or "eq")
    if opfn is None:
        return False
    try:
        return bool(opfn(left, right))
    except Exception:  # noqa: BLE001
        return False

async def branch_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    cfg = _cfg(state)
    nid = cfg.get("id")
    chosen = cfg.get("default_case") or "false"
    for case in cfg.get("cases") or []:
        conds = case.get("conditions") or []
        if conds and all(_match_one(c, state) for c in conds):
            chosen = case.get("id")
            break
    sp.set(state, _BRANCH_CHOICE_KEY, chosen)
    variables.set_outputs(state, nid, {"branch": chosen})
    sp.set(state, NODE_DETAIL_KEY, {"type": "branch", "choice": chosen})
    return state

def branch_router(case_targets: Dict[str, Optional[str]],
                  default_target: Optional[str]):
    """构造 branch 节点路由器：按命中的 case id 选对应目标节点。"""
    async def _route(state: SynapseState) -> str:
        choice = sp.get(state, _BRANCH_CHOICE_KEY)
        target = case_targets.get(choice) or default_target or "final_node"
        return target
    return _route

async def answer_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    cfg = _cfg(state)
    nid = cfg.get("id")
    tpl = cfg.get("template")
    if tpl is None:
        tpl = cfg.get("prompt") or ""
    out = variables.render(tpl, state)
    state.final_output = _as_str(out)
    state.done = True
    variables.set_outputs(state, nid, {"output": out})
    sp.set(state, NODE_DETAIL_KEY, {"type": "answer", "chars": len(state.final_output)})
    return state
