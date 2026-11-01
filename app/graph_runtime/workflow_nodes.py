"""graph_runtime/workflow_nodes.py — Dify 风格通用工作流节点（纯增量）。

节点配置统一从 sp.get(state,"_node_cfg") 读取（由 wrap_program_node 注入，
仅工作流/程序运行期存在；默认 agent loop 不会走到这些 handler）。

节点：
  start_node     开始：声明输入，暴露 sys.query
  llm_call_node  单次确定性 LLM（prompt 模板，不自主调工具）
  knowledge_node 知识检索（复用集成态 RAGPipeline）
  code_node      代码（默认关闭，受限执行）
  branch_node    IF/ELSE 条件分支（择一，配合 branch_router）
  answer_node    输出：模板渲染并收尾
"""
from __future__ import annotations

import asyncio
import operator
from typing import Any, Dict, List, Optional

from synapse_agent import SynapseState
from synapse_agent.keys import LAST_USAGE_KEY, NODE_DETAIL_KEY
from app.state_schema import sp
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


# ---------------- 开始 ----------------
async def start_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    cfg = _cfg(state)
    variables.set_outputs(state, cfg.get("id", "start"), {
        "query": variables.sys_query(state),
    })
    return state


# ---------------- 单次 LLM ----------------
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
    r = await ctx.router.chat(msgs, model=ctx._active_model(), max_tokens=max_tokens)
    text = r.content or ""
    if r.usage:
        sp.set(state, LAST_USAGE_KEY, r.usage)
    state.messages.append({"role": "assistant", "content": text})
    variables.set_outputs(state, nid, {"text": text, "output": text})
    sp.set(state, NODE_DETAIL_KEY, {"type": "llm_call", "chars": len(text)})
    return state


# ---------------- 知识检索 ----------------
async def knowledge_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    cfg = _cfg(state)
    nid = cfg.get("id")
    q = _as_str(variables.render(cfg.get("query") or "", state)).strip() \
        or variables.sys_query(state)
    top_k = int(cfg.get("top_k") or 4)
    contexts: List[str] = []
    note = ""
    try:
        from app.integration import get_integration_state
        rag = get_integration_state().get("rag_pipeline")
        if rag is None:
            note = "未配置知识库（集成态无 RAGPipeline）"
        else:
            res = await asyncio.to_thread(rag.search, q, top_k=top_k)
            contexts = list(res.contexts or [])
    except Exception as e:  # noqa: BLE001
        note = f"知识检索异常：{type(e).__name__}: {e}"
    joined = "\n\n".join(contexts)
    variables.set_outputs(state, nid, {
        "result": contexts, "contexts": contexts, "text": joined, "note": note,
    })
    sp.set(state, NODE_DETAIL_KEY, {"type": "knowledge", "hits": len(contexts), "note": note})
    return state


# ---------------- 代码（默认关闭） ----------------
_SAFE_BUILTINS = {
    "len": len, "range": range, "enumerate": enumerate, "zip": zip,
    "min": min, "max": max, "sum": sum, "sorted": sorted, "abs": abs,
    "round": round, "list": list, "dict": dict, "set": set, "str": str,
    "int": int, "float": float, "bool": bool, "map": map, "filter": filter,
    "any": any, "all": all, "print": print,
}


async def code_node(state: SynapseState, ctx: NodeContext) -> SynapseState:
    cfg = _cfg(state)
    nid = cfg.get("id")
    if not get_config().program.allow_code_node:
        err = "code 节点默认关闭（program.allow_code_node=true 才允许执行）"
        variables.set_outputs(state, nid, {"result": None, "error": err})
        return state
    code = cfg.get("code") or ""
    params = variables.render(cfg.get("params") or {}, state)
    ns: Dict[str, Any] = {"params": params}
    try:
        exec(code, {"__builtins__": _SAFE_BUILTINS}, ns)  # noqa: S102 受限内置 + 门控
        result = ns.get("result")
        variables.set_outputs(state, nid, {"result": result, "error": None})
    except Exception as e:  # noqa: BLE001
        variables.set_outputs(state, nid, {"result": None,
                                          "error": f"{type(e).__name__}: {e}"})
    return state


# ---------------- 条件分支 ----------------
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


# ---------------- 输出 ----------------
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
