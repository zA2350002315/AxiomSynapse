"""builtin_tools —— 历史模块，现仅保留 extract_image_urls 的兼容导出。

生图能力已独立为 ``app/image_backends`` + 独立 MCP server（``app/mcp_image_server``），
主代理与子代理都经该 MCP server 的 ``image_gen`` 工具生图，不再在此处内建注册。
这里 re-export ``extract_image_urls``，避免改动 agent_engine / agent_worker 的导入路径。
"""
from app.image_backends import extract_image_urls  # noqa: F401

__all__ = ["extract_image_urls"]
