"""subagent.py — 轻量隔离上下文子代理原语（替代多套重复协作/编排/Worker 系统）。

- ``mode="readonly"``（默认）：多个子任务经 ``asyncio.gather`` 真并发执行，只读隔离、免审批；
- ``mode="write"``：父调用处统一触发一次 HITL 审批，放行后在共享工作区按声明顺序串行执行，避免并发写冲突；
- 每个子任务使用独立 ``SynapseState``（不污染主会话上下文），同步返回结构化摘要与改动文件清单。
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Dict, List

from app.services.state_schema import sp
from synapse_agent import SynapseGraph, SynapseState


def subagent_needs_approval(args: Dict[str, Any]) -> bool:
    """判断一次 subagent 调用是否包含 write 模式子任务（供父层 HITL 一次性门控）。"""
    tasks = args.get("tasks") if isinstance(args, dict) else None
    if not isinstance(tasks, list):
        return False
    return any(
        isinstance(t, dict) and str(t.get("mode", "readonly")).strip().lower() == "write"
        for t in tasks
    )


def _extract_files_touched(state: SynapseState) -> List[str]:
    touched: List[str] = []
    seen = set()
    for entry in getattr(state, "tool_calls_log", None) or []:
        if not isinstance(entry, dict) or not entry.get("ok"):
            continue
        name = str(entry.get("name") or "")
        args = entry.get("args") or {}
        if name in ("write_file", "edit_file", "delete_file"):
            p = str(args.get("path") or "").strip()
            if p and p not in seen:
                seen.add(p)
                touched.append(p)
        elif name == "move_file":
            for k in ("source", "destination"):
                p = str(args.get(k) or "").strip()
                if p and p not in seen:
                    seen.add(p)
                    touched.append(p)
    return touched


async def _run_one_subtask(
    agent: Any,
    parent_id: str,
    task: Dict[str, Any],
    max_steps: int,
    timeout: int,
) -> Dict[str, Any]:
    role = str(task.get("role") or "researcher").strip() or "researcher"
    prompt = str(task.get("prompt") or "").strip()
    mode = str(task.get("mode") or "readonly").strip().lower()
    if mode not in ("readonly", "write"):
        mode = "readonly"
    if not prompt:
        return {"role": role, "mode": mode, "ok": False, "summary": "任务 prompt 为空", "files_touched": []}

    user_msg = (
        f"[子代理角色: {role} | 模式: {mode}]\n"
        f"{'仅允许使用只读工具检索与分析，严禁修改文件。' if mode == 'readonly' else '允许按要求精准修改工作区文件并做最小验证。'}\n\n"
        f"{prompt}"
    )
    sub = SynapseState(
        thread_id=f"{parent_id}:sub:{uuid.uuid4().hex[:8]}",
        messages=[{"role": "user", "content": user_msg}],
        max_steps=max_steps,
    )
    sp.set(sub, "_subgraph", True)
    sp.set(sub, "_read_only", mode == "readonly")
    if mode == "write":
        sp.set(sub, "_parent_approved_writes", True)

    fns = getattr(agent, "_node_fns", None)
    if not fns:
        agent._build_graph()
        fns = agent._node_fns

    sub_app = SynapseGraph(state_schema=SynapseState, checkpoint_saver=None)
    sub_app.add_node("llm_node", fns["llm_node"])
    sub_app.add_node("tool_node", fns["tool_node"])
    if fns.get("verify_node"):
        sub_app.add_node("verify_node", fns["verify_node"])
    sub_app.add_node("final_node", fns["final_node"])
    sub_app.add_router("llm_node", fns["route_llm"])
    sub_app.add_router("tool_node", fns["route_tool"])
    if fns.get("route_verify"):
        sub_app.add_router("verify_node", fns["route_verify"])
    sub_app.set_entry_point("llm_node")

    try:
        res = await asyncio.wait_for(sub_app.run(sub), timeout=timeout)
        out = res.final_output
        if not out:
            for m in reversed(res.messages):
                if m.get("role") == "assistant" and m.get("content"):
                    out = str(m["content"])
                    break
        return {
            "role": role,
            "mode": mode,
            "ok": not bool(res.error),
            "summary": (out or res.error or "(子任务无输出)")[:4000],
            "files_touched": _extract_files_touched(res),
            "steps": getattr(res, "step_count", 0),
        }
    except asyncio.TimeoutError:
        return {
            "role": role,
            "mode": mode,
            "ok": False,
            "summary": f"子任务超时（>{timeout}s）",
            "files_touched": [],
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "role": role,
            "mode": mode,
            "ok": False,
            "summary": f"子任务运行异常: {type(exc).__name__}: {exc}",
            "files_touched": [],
        }


def make_subagent_tool(agent: Any):
    """绑定到指定 ToolAgent 实例的 subagent 工具函数。"""

    async def subagent(
        tasks: List[Dict[str, Any]],
        max_steps: int = 15,
        timeout: int = 120,
    ) -> str:
        """启动一个或多个隔离上下文的子代理执行任务（只读任务并发、写任务串行）。

        Args:
            tasks: 子任务列表，每项为 ``{"role": "角色名", "prompt": "清晰任务指令", "mode": "readonly"|"write"}``（最多 6 个）。
            max_steps: 单个子任务最大推理步数（默认 15，上限 25）。
            timeout: 单个子任务超时秒数（默认 120，上限 300）。
        """
        from synapse_agent.tools import tool_error

        if not isinstance(tasks, list) or not tasks:
            return tool_error("invalid_params", "tasks 必须为非空列表", retryable=True)
        if len(tasks) > 6:
            return tool_error("invalid_params", "单次最多启动 6 个子代理任务", retryable=True)

        parent_id = ""
        try:
            parent_id = agent._thread_id_ctx.get() or ""
        except Exception:  # noqa: BLE001
            parent_id = ""
        if ":sub:" in parent_id:
            return tool_error("subagent_nested_denied", "子代理内部禁止再嵌套启动 subagent", retryable=False)
        parent_id = parent_id or f"sub_{uuid.uuid4().hex[:6]}"

        eff_steps = max(1, min(int(max_steps or 15), 25))
        eff_timeout = max(5, min(int(timeout or 120), 300))

        readonly_items: List[tuple[int, Dict[str, Any]]] = []
        write_items: List[tuple[int, Dict[str, Any]]] = []
        for idx, t in enumerate(tasks):
            if not isinstance(t, dict):
                continue
            m = str(t.get("mode", "readonly")).strip().lower()
            if m == "write":
                write_items.append((idx, t))
            else:
                readonly_items.append((idx, t))

        results_by_idx: Dict[int, Dict[str, Any]] = {}

        # 只读子任务并发执行
        if readonly_items:
            ro_results = await asyncio.gather(*(
                _run_one_subtask(agent, parent_id, t, eff_steps, eff_timeout)
                for _, t in readonly_items
            ))
            for (idx, _), r in zip(readonly_items, ro_results):
                results_by_idx[idx] = r

        # 写子任务按声明顺序串行执行，避免工作区并发写冲突
        for idx, t in write_items:
            results_by_idx[idx] = await _run_one_subtask(agent, parent_id, t, eff_steps, eff_timeout)

        ordered = [results_by_idx[i] for i in sorted(results_by_idx)]
        return json.dumps({"results": ordered}, ensure_ascii=False, indent=2)

    subagent.__name__ = "subagent"
    subagent.__qualname__ = "subagent"
    return subagent
