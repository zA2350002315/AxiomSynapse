"""agent_worker 工具构建回归测试。

背景：agent_worker.py 曾出现 `_build_tools(state.thread_id)` 调用与无参定义
`_build_tools(self)` 签名不匹配的潜伏 bug（配置子代理即 TypeError，且无测试命中）。
本测试锁定签名一致性 + 构建输出形态，防止回归。
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from app.agent_worker import AgentWorker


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
