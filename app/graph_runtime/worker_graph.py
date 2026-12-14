"""graph_runtime/worker_graph.py — 子 Agent 最小循环图装配（2026-09-11 从 agent_worker.py 外置）。

图装配统一收在本包：主引擎拓扑见 build_graph（__init__.py），子 Agent 拓扑见本模块。
AgentWorker 只负责组装依赖（router/registry/cot/saver/system_prompt/model），
不再自带图闭包——与主引擎「引擎组装依赖、graph_runtime 装配图」的分工一致。

拓扑刻意保持精简（llm_node → tool_node → llm_node → final）：子 Agent 是委派执行器，
不挂 planner/verify/approval/quality-gate——审批边界留在主引擎层（写类工具由主 Agent
HITL 后才委派），子 Agent 只拿只读工具子集，见 agent_worker.AgentWorker 文档。

行为与外置前逐字等价（仅 self. → worker.），由 tests/test_agent_worker_tools.py 与
委派链路测试守护。
"""
from __future__ import annotations

from typing import Any

from synapse_agent import SynapseGraph, SynapseState
from synapse_agent.keys import (
    ENGINE_WARNS_KEY, LAST_INPUT_KEY, LAST_OUTPUT_KEY, LAST_TOOL_CALL_KEY,
    LAST_USAGE_KEY, TOOL_CALL_KEY,
)
from synapse_agent.llm import _REASONING_FALLBACK  # 工具轮 reasoning 回传占位（与 llm.normalize_input 同源）
from app.services.state_schema import sp
from app.models.image_backends import extract_image_urls  # 生图结果链接收集
from app.services.tool_args import parse_tool_args


def build_worker_graph(worker: Any) -> SynapseGraph:
    """为 AgentWorker 装配最小工具循环图（与原 AgentWorker._build_graph 等价）。

    :param worker: 鸭子类型依赖容器，需暴露：
        system_prompt / model / router / registry / cot / saver / _build_tools()。
    """

    app = SynapseGraph(state_schema=SynapseState, checkpoint_saver=worker.saver)

    @app.node("llm_node", max_retries=1)
    async def llm_node(state: SynapseState) -> SynapseState:
        sp.pop(state, TOOL_CALL_KEY, None)
        state.tool_calls = None
        system_msg = {"role": "system", "content": worker.system_prompt}
        result = await worker.router.chat(
            [system_msg, *state.messages], model=worker.model, tools=worker._build_tools()
        )
        if result.usage:
            sp.set(state, LAST_USAGE_KEY, result.usage)
            # 可视化：详情抽屉「输入预览」（最近 user/tool 消息，有界截断）
            _msgs = [system_msg, *state.messages]
            _recent = [m for m in _msgs if m.get("role") in ("user", "tool")][-2:]
            sp.set(state, LAST_INPUT_KEY, "\n".join(
                f"[{m.get('role', '?')}] {str(m.get('content', ''))[:400]}" for m in _recent
            ) or "(无上下文)")
        cleaned, thoughts = worker.cot.extract(result.content)
        # 推理模型的 reasoning_content（独立思考通道）优先于 content 内嵌 <thought>
        if result.reasoning:
            thoughts = [result.reasoning] + thoughts
        if thoughts:
            state.thinking_logs.extend(thoughts)
        assistant_msg: dict = {"role": "assistant", "content": cleaned}
        if result.reasoning:
            assistant_msg["reasoning_content"] = result.reasoning
        if result.tool_calls:
            # 工具调用轮：reasoning_content 必须带（thinking 模式后续请求回传义务，
            # 缺失会导致 DeepSeek 等 400）。优先模型 reasoning，回退 CoT，再补占位。
            if not assistant_msg.get("reasoning_content"):
                assistant_msg["reasoning_content"] = (
                    "".join(thoughts) if thoughts else _REASONING_FALLBACK
                )
            calls = []
            for tc in result.tool_calls:
                fn = tc["function"]
                _args, _warn = parse_tool_args(fn["arguments"], fn["name"])
                if _warn:
                    sp.setdefault(state, ENGINE_WARNS_KEY, []).append(_warn)
                calls.append({"action": fn["name"], "args": _args, "id": tc["id"]})
            state.tool_calls = calls
            assistant_msg["tool_calls"] = result.tool_calls
            # 可视化：详情抽屉「LLM 决策输出」（回复摘要 + 调用的工具）
            _out = []
            if cleaned:
                _out.append(cleaned[:700])
            _out.append("🔧 调用: " + ", ".join(call["action"] for call in calls))
            sp.set(state, LAST_OUTPUT_KEY, "\n".join(_out))
        else:
            state.done = True
            sp.set(state, LAST_OUTPUT_KEY, (cleaned[:700] if cleaned else "(空响应)") + "\n（决策：直接收尾，不调用工具）")
        state.messages.append(assistant_msg)
        return state

    @app.router("llm_node")
    async def route_llm(state: SynapseState) -> str:
        call = sp.get(state, TOOL_CALL_KEY)
        if state.tool_calls or call:
            return "tool_node"
        return "final_node" if state.done else "__END__"

    @app.node("tool_node")
    async def tool_node(state: SynapseState) -> SynapseState:
        call = sp.pop(state, TOOL_CALL_KEY, None)
        calls = state.tool_calls or ([call] if call else [])
        state.tool_calls = None
        # Consume every call in the model's batch. Preserve ordering for custom
        # tools whose side effects are not explicitly declared read-only.
        for call in calls:
            args = dict(call.get("args", {}))
            result = await worker.registry.acall_with(call["action"], args)
            if result.ok:
                state.generated_images.extend(extract_image_urls(str(result.result)))
            sp.set(state, LAST_TOOL_CALL_KEY, {
                "name": result.name, "args": args, "ok": result.ok,
                "error": result.error if not result.ok else None,
            })
            text = str(result.result) if result.ok else f"[工具 {result.name} 报错] {result.error}"
            if len(text) > 4000:
                text = text[:4000] + "…"
            state.tools_used.append(result.name)
            state.messages.append({
                "role": "tool", "tool_call_id": call.get("id"), "content": text,
            })
        return state

    @app.router("tool_node")
    async def route_tool(state: SynapseState) -> str:
        return "llm_node"  # 工具结果交回 LLM 总结（子 Agent 第二步出最终结论）

    @app.node("final_node")
    async def final_node(state: SynapseState) -> SynapseState:
        # 安全取最终回复：从后往前找最近的 assistant 消息（只取 assistant，
        # 绝不能取 user/tool 消息的 content）。
        _final_text = ""
        for _m in reversed(state.messages):
            if _m.get("role") == "assistant":
                _final_text = _m.get("content") or ""
                break
        state.final_output = _final_text
        return state

    app.set_entry_point("llm_node")
    return app
