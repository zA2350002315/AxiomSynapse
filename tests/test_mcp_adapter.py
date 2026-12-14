"""MCPToolAdapter 测试：握手/工具清单拉取/动态注册/透传调用/错误捕获/生命周期。"""
import asyncio
import sys

import pytest

from app.mcp.adapter import MCPRPCError, MCPToolAdapter
from synapse_agent import ToolRegistry

SERVER_CODE = "from app.mcp.adapter import mock_stdio_server; mock_stdio_server()"


def run(coro):
    return asyncio.run(coro)


def make_adapter(name="mock"):
    return MCPToolAdapter(command=[sys.executable, "-c", SERVER_CODE], name=name)


# ============================================================================


def test_initialize_handshake_and_list_tools():
    adapter = make_adapter()

    async def main():
        async with adapter:
            info = adapter._server_info
            tools = await adapter.list_tools()
            return info, tools

    info, tools = run(main())
    assert info["name"] == "mock-stdio-server"
    assert {t["name"] for t in tools} == {"echo", "add", "cat_image"}
    echo = next(t for t in tools if t["name"] == "echo")
    assert echo["inputSchema"]["required"] == ["message"]


def test_register_to_synapse_maps_json_schema():
    registry = ToolRegistry()
    adapter = make_adapter()

    async def main():
        async with adapter:
            return adapter.register_to_synapse(registry)

    names = run(main())
    assert names == ["echo", "add", "cat_image"]
    # 参数 schema 与 MCP inputSchema 一致，校验模型生效
    assert registry.get("echo").parameters["required"] == ["message"]
    assert registry.get("add").parameters["properties"]["a"]["type"] == "number"


def test_call_mcp_tool_through_registry():
    registry = ToolRegistry()
    adapter = make_adapter()

    async def main():
        async with adapter:
            adapter.register_to_synapse(registry)
            res = await registry.acall("echo", message="hi mcp")
            res2 = await registry.acall("add", a=2.5, b=1.5)
            return res, res2

    res, res2 = run(main())
    assert res.ok
    assert res.result["text"] == "[echo] hi mcp"
    assert res.result["is_error"] is False

    assert res2.ok and res2.result["text"] == "4"


def test_image_content_parsed():
    registry = ToolRegistry()
    adapter = make_adapter()

    async def main():
        async with adapter:
            adapter.register_to_synapse(registry)
            return await registry.acall("cat_image")

    res = run(main())
    assert res.ok
    assert len(res.result["images"]) == 1
    assert res.result["images"][0]["mimeType"] == "image/png"
    assert res.result["images"][0]["data_len"] > 0


def test_argument_validation_uses_input_schema():
    registry = ToolRegistry()
    adapter = make_adapter()

    async def main():
        async with adapter:
            adapter.register_to_synapse(registry)
            # 缺必填参数 → 框架 pydantic 校验拦截（不会打到 server）
            return await registry.acall("echo")

    res = run(main())
    assert not res.ok
    assert "字段[message]" in res.error


def test_server_error_captured_as_tool_result_error():
    registry = ToolRegistry()
    adapter = make_adapter()

    async def main():
        async with adapter:
            adapter.register_to_synapse(registry)
            # 未知工具在注册表层被拒 → ToolResult.error（不崩图）
            unknown = await registry.acall("no_such_tool")
            return unknown

    unknown = run(main())
    assert not unknown.ok and "Unknown tool" in unknown.error


def test_rpc_timeout_raises_readable_error():
    adapter = MCPToolAdapter(
        command=[sys.executable, "-c", "import time; time.sleep(10)"],
        timeout=0.3,
    )

    async def main():
        async with adapter:
            pass  # 握手即超时（server 不回 initialize）

    with pytest.raises(Exception, match="超时|timeout"):
        run(main())


def test_context_manager_closes_subprocess():
    adapter = make_adapter()

    async def main():
        async with adapter:
            assert adapter._initialized is True  # 运行中：已握手
        return adapter

    adapter = run(main())
    # 退出后会话已关闭、状态复位（官方 SDK 统一管理子进程）
    assert adapter._initialized is False
    assert adapter._session is None
    # close() 幂等：再次调用不抛错
    run(adapter.close())


def test_unknown_tool_via_adapter_raises():
    adapter = make_adapter()

    async def main():
        async with adapter:
            await adapter.call_tool("nope")

    with pytest.raises(MCPRPCError, match="未知 MCP 工具"):
        run(main())


def test_call_tool_raw_str_content_no_crash():
    """非结构化 Content（raw str）不崩溃 —— 修复 get_template/fetch_template TypeError。

    回归（2026-09-03 会话记录 34414/34416）：comfy-mcp 偶发把原始文本而非
    TextContent 对象塞进 result.content，旧代码 `c.model_dump()` 对 str 抛
    AttributeError（表现为『工具执行异常：TypeError』）。现兜底包装为 text content。
    """
    from types import SimpleNamespace

    adapter = make_adapter()

    class _FakeSession:
        async def call_tool(self, name, arguments):  # noqa: ARG002
            # 同时含 标准 TextContent 与 裸 str 的混合 content
            return SimpleNamespace(
                isError=False,
                content=[
                    SimpleNamespace(model_dump=lambda: {"type": "text", "text": "ok"}),
                    "raw unexpected string content",
                ],
            )

    async def main():
        adapter._session = _FakeSession()
        adapter._tools = {"t": {"inputSchema": {}}}
        return await adapter.call_tool("t", {})

    result = run(main())
    texts = [c for c in result.content if c.get("type") == "text"]
    assert any("ok" in c.get("text", "") for c in texts)
    assert any("raw unexpected" in c.get("text", "") for c in texts), "裸 str 应被包装为 text"


def test_graph_parameter_coercion_preserves_omitted_mcp_optionals():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.services.tool_args import validate_and_coerce
    adapter = make_adapter()
    schema = {"type": "object", "properties": {"path": {"type": "string"},
        "head": {"type": "integer"}, "tail": {"type": "integer"},
        "encoding": {"type": "string", "default": "utf-8"}}, "required": ["path"]}
    adapter._tools = {"read_text_file": {"inputSchema": schema}}
    adapter._session = SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(
        isError=False, content=[{"type": "text", "text": "proof"}])))
    registry = ToolRegistry()
    adapter.register_to_synapse(registry)
    args, _ = validate_and_coerce({"path": "proof.txt"}, registry.get_param_model("read_text_file"))
    result = run(registry.acall_with("read_text_file", args))
    assert result.ok and result.result["text"] == "proof"
    adapter._session.call_tool.assert_awaited_once_with("read_text_file", {"path": "proof.txt", "encoding": "utf-8"})


def test_invalid_mcp_input_is_a_failed_result_before_rpc():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    adapter = make_adapter()
    adapter._tools = {"read_text_file": {"inputSchema": {"type": "object", "properties": {
        "path": {"type": "string"}, "head": {"type": "integer"}}, "required": ["path"]}}}
    adapter._session = SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(isError=False, content=[])))
    result = run(adapter.call_tool("read_text_file", {"path": "proof.txt", "head": None}))
    assert result.is_error and "head" in result.text()
    adapter._session.call_tool.assert_not_called()
