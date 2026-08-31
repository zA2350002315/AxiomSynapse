"""A2A 委派工具 MCP server（独立 stdio 进程）：暴露 ``a2a_delegate`` 供主代理调用。

主代理通过 MCPToolAdapter 把本 server 当工具接入；``a2a_delegate`` 内部经
``app.a2a_client.delegate_to_agent`` 向生态内其他 agent 发 ``message/send``，
返回其回复文本。复用既有的独立 stdio MCP server 模式（零侵入主代理图）。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from mcp.server.mcpserver import MCPServer  # mcp 2.x：FastMCP 更名 MCPServer

mcp = MCPServer("synapse-a2a")


@mcp.tool()
def a2a_delegate(agent_ref: str, task: str) -> str:
    """委派任务给生态内另一个 agent（A2A 协议），并在回复中附带协作转录标记。

    agent_ref: 目标 agent 的注册 id（在 a2a_registry.json 中，如 "colleague-ai"）或完整 URL（含 /a2a）。
    task: 要委派的自然语言任务描述。
    返回目标 agent 的回复文本；若对端为同构 SynapseAgent，末尾附带 [a2a-dlg:<id>]
    标记，主代理 UI 会自动内联展开对方 Agent 的协作对话。
    """
    from app.a2a_client import delegate_and_record

    return delegate_and_record(agent_ref, task)


if __name__ == "__main__":
    mcp.run(transport="stdio")
