"""graph_runtime/variables.py — 工作流节点间变量系统（Dify 风格）。

- 每个节点执行后把产出写入变量表（scratchpad ``_variables``：node_id -> {field: value}）
- 模板中用 ``{{node_id.field}}`` 引用上游产出；``{{sys.query}}`` 取当前用户输入
- render 递归替换字符串/字典/列表；整条恰好是一个引用时返回原始值（保留非字符串类型）

仅工作流图使用；默认 agent loop 不调用即零开销。
"""
from __future__ import annotations

import re
from typing import Any

from synapse_agent import SynapseState
from app.services.state_schema import sp

_STORE_KEY = "_variables"
_REF_RE = re.compile(r"\{\{\s*([A-Za-z_][\w.]*)\s*\}\}")


def _store(state: SynapseState) -> dict[str, Any]:
    d = sp.get(state, _STORE_KEY)
    if not isinstance(d, dict):
        d = {}
        sp.set(state, _STORE_KEY, d)
    return d


def sys_query(state: SynapseState) -> str:
    """最近一条用户文本（等价 Dify 的 sys.query）。"""
    for m in reversed(state.messages):
        if m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, list):
            c = "".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
        return str(c or "")
    return ""


def set_outputs(state: SynapseState, node_id: str, outputs: Any) -> None:
    """登记节点产出：dict 按字段展开，标量整体存为 value。"""
    store = _store(state)
    store[node_id] = outputs if isinstance(outputs, dict) else {"value": outputs}


def _lookup(state: SynapseState, path: str) -> Any:
    node, _, field = path.partition(".")
    if node == "sys":
        if field == "query":
            return sys_query(state)
        return None
    data = _store(state).get(node)
    if not field:
        return data
    if isinstance(data, dict):
        return data.get(field)
    return data


def render(value: Any, state: SynapseState) -> Any:
    """递归渲染：替换字符串模板，dict/list 逐元素处理。"""
    if isinstance(value, str):
        # 整条恰好一个引用 → 返回原始值（可能是 list/dict/数字）
        whole = _REF_RE.fullmatch(value.strip())
        if whole and value.strip() == whole.group(0):
            return _lookup(state, whole.group(1))
        return _REF_RE.sub(lambda m: _stringify(_lookup(state, m.group(1))), value)
    if isinstance(value, dict):
        return {k: render(v, state) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, state) for v in value]
    return value


def _stringify(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    try:
        import json
        return json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(v)
