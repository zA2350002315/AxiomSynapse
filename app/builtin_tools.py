"""builtin_tools —— 历史模块，现仅保留 extract_image_urls 的兼容导出。

生图能力（2026-08-29 起）收编为主代理内建工具 ``image_gen``（tools_builtin.py 直调
``app/image_backends``），无独立 MCP server / 子代理通道；配置单一源 = models.json
的 purpose:image 条目（``app/image_config`` 适配层）。
这里 re-export ``extract_image_urls``，避免改动 agent_engine / agent_worker 的导入路径。
"""
from app.image_backends import extract_image_urls  # noqa: F401

__all__ = ["extract_image_urls"]
