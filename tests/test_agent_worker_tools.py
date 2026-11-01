"""agent_worker 工具构建回归测试。

背景：agent_worker.py 曾出现 `_build_tools(state.thread_id)` 调用与无参定义
`_build_tools(self)` 签名不匹配的潜伏 bug（配置子代理即 TypeError，且无测试命中）。
本测试锁定签名一致性 + 构建输出形态，防止回归。
"""
from __future__ import annotations

import inspect
import asyncio
from types import SimpleNamespace

from app.agent_worker import AgentWorker
from app.graph_runtime.worker_graph import build_worker_graph
from synapse_agent import CoTProcessor, LLMResult, MemoryCheckpointSaver, SynapseState, ToolRegistry


def test_build_tools_signature_takes_no_extra_args():
    """_build_tools 只能是 (self)——曾有误传 thread_id 的调用导致运行时 TypeError。"""
    sig = inspect.signature(AgentWorker._build_tools)
    assert list(sig.parameters) == ["self"], f"签名漂移: {sig}"


def test_build_tools_returns_openai_format():
    """_build_tools 输出 OpenAI function-calling 格式（type/function.name/parameters）。"""
    worker = object.__new__(AgentWorker)  # 跳过 __init__（无需真实 router/registry 连接）
    worker.registry = SimpleNamespace(list_tools=lambda: [
        SimpleNamespace(name="fs_read", description="读文件",
                        parameters={"type": "object", "properties": {}}),
    ])
    tools = worker._build_tools()
    assert isinstance(tools, list) and len(tools) == 1
    tc = tools[0]
    assert tc["type"] == "function"
    assert tc["function"]["name"] == "fs_read"
    assert tc["function"]["description"] == "读文件"
    assert tc["function"]["parameters"] == {"type": "object", "properties": {}}


def test_worker_executes_entire_model_tool_batch_and_preserves_pairing():
    async def scenario():
        seen = []
        calls = [{"id": str(i), "type": "function", "function": {
            "name": "read", "arguments": '{"value": ' + str(i) + '}'}} for i in range(3)]
        registry = ToolRegistry()
        def read(value: int):
            seen.append(value)
            return value
        registry.register(read)
        turns = []
        async def chat(messages, **kwargs):
            turns.append(list(messages))
            return LLMResult(content="done" if len(turns) > 1 else "", model="offline",
                             tool_calls=[] if len(turns) > 1 else calls)
        worker = SimpleNamespace(registry=registry, router=SimpleNamespace(chat=chat),
                                 saver=MemoryCheckpointSaver(), cot=CoTProcessor(),
                                 model="offline", system_prompt="test", _build_tools=lambda: [])
        result = await build_worker_graph(worker).run(SynapseState(thread_id="worker-batch"))
        assert seen == [0, 1, 2]
        assert result.final_output == "done" and len(turns) == 2
        assert [m["tool_call_id"] for m in turns[1] if m["role"] == "tool"] == ["0", "1", "2"]
        assert next(m["tool_calls"] for m in turns[1] if m.get("tool_calls")) == calls
    asyncio.run(scenario())
