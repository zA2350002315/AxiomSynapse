"""program/debug_run.py — 画布内「试运行」：物化局部工作流 → 跑一遍 → 回收逐节点产出。

- 不改全局图 / 默认 loop（局部 build_graph + assign_global=False）
- 返回：执行顺序 order、逐节点产出 outputs、分支选择、最终输出 final、错误 error
- 标记 _subgraph：禁用 HITL 挂起，避免试运行卡在等待审批
"""
from __future__ import annotations

import uuid
from typing import Any

from synapse_agent import SynapseState
from app.services.state_schema import sp
from app.graph_runtime import variables


def _json_safe(v: Any) -> Any:
    """尽力转成可 JSON 序列化的结构（节点产出可能含自定义对象）。"""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, dict):
        return {str(k): _json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_json_safe(x) for x in v]
    return str(v)


async def run_workflow_debug(agent, artifact_dict: dict[str, Any], query: str,
                             max_steps: int = 0) -> dict[str, Any]:
    """对一份工作流 artifact（dict）做试运行。

    :param artifact_dict: ProgramArtifact.model_dump 同构的 dict
    :param query: 模拟的用户输入（sys.query）
    """
    from app.graph_runtime import build_graph
    from app.program.schema import ProgramArtifact

    art = ProgramArtifact.model_validate(artifact_dict)
    local_app = build_graph(agent, spec=art.to_graph_spec(), assign_global=False)

    tid = f"debug:{uuid.uuid4().hex[:10]}"
    state = SynapseState(
        thread_id=tid,
        messages=[{"role": "user", "content": query or ""}],
        max_steps=max_steps,
    )
    sp.set(state, "_subgraph", True)

    error: str | None = None
    final_state: SynapseState
    try:
        final_state = await local_app.run(state)
    except Exception as exc:  # noqa: BLE001 - 试运行失败如实回传，不抛出到前端
        error = f"{type(exc).__name__}: {exc}"
        final_state = state

    store = sp.get(final_state, variables._STORE_KEY)
    store = store if isinstance(store, dict) else {}
    # dict 保留插入顺序 = 节点实际执行顺序（分支未走的节点不在其中）
    order = list(store.keys())
    outputs = {nid: _json_safe(fields) for nid, fields in store.items()}
    branch_choice = sp.get(final_state, "_branch_choice")

    return {
        "order": order,
        "outputs": outputs,
        "branch_choice": branch_choice,
        "final": _json_safe(getattr(final_state, "final_output", None)),
        "error": error or getattr(final_state, "error", None),
    }
