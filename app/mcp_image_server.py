"""image MCP server —— 把生图能力独立成一个 MCP server。

主代理与所有子代理都可作为 MCP 客户端连它，从而「共用同一套生图能力」。
生图相关的 API 配置（后端 / 模型 / key 环境变量名）单一数据源是 models.json 中
purpose=="image" 的模型条目（经 app.image_config 适配层读取），不再有独立
image_config.json 文件，也不在主代理代码里硬编码。

工具::

    image_gen(prompt, size="1024x1024", n=1, backend="")  → 生成图并返回 /generated/ 链接
    list_image_backends()                                  → 列出当前已配置后端（供模型感知）

运行（stdio，由主引擎 / 子代理经 MCPToolAdapter 拉起，无需手动启动）::

    python app/mcp_image_server.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Dict, List

# 确保本文件作为脚本（python app/mcp_image_server.py）启动时，项目根在 sys.path，
# 从而 `from app.image_backends import ...` 可解析（无论由主引擎还是子代理进程拉起）。
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mcp.server.fastmcp import FastMCP  # noqa: E402

from app.image_backends import generate  # noqa: E402
from app.image_config import load_config  # noqa: E402

SERVER_NAME = "synapse-image"


def _resolve_backend(config: Dict[str, object], backend: str) -> Dict[str, object]:
    """按名称取后端；空/缺失则取 default。"""
    backends = config.get("backends", {})
    if backend and backend in backends:
        return backends[backend]
    default_id = config.get("default")
    if default_id and default_id in backends:
        return backends[default_id]
    # 兜底第一个
    if backends:
        return next(iter(backends.values()))
    raise ValueError("image_config.json 中没有可用的生图后端")


mcp = FastMCP(SERVER_NAME)


@mcp.tool()
def image_gen(prompt: str, size: str = "1024x1024", n: int = 1, backend: str = "") -> str:
    """根据文字描述生成一张图片并返回可在对话中直接展示的链接。

    prompt: 画面描述（中文亦可，写清风格/主体/构图/配色）；
    size: 尺寸，如 1024x1024 / 1024x1792 / 1792x1024，默认 1024x1024；
    n: 生成张数（默认1，最多4）；
    backend: 生图后端 id（对应 models.json 里 purpose:image 的模型 id，留空用默认后端）。
    返回 markdown 图片链接（/generated/xxx.png），失败返回错误文本。
    """
    config = load_config()
    try:
        cfg = _resolve_backend(config, backend or "")
    except ValueError as e:
        return f"[image_gen 失败] {e}"
    return generate(cfg, prompt, size=size, n=n)


@mcp.tool()
def list_image_backends() -> str:
    """列出当前已配置的生图后端（名称/id/类型/模型），供模型选择后端时参考。"""
    config = load_config()
    backends = config.get("backends", {})
    if not backends:
        return "（当前没有配置任何生图后端，请在 image_config.json 中添加）"
    lines = [f"当前生图后端（默认：{config.get('default')}）："]
    for bid, b in backends.items():
        kind = b.get("backend", "openrouter")
        model = b.get("model", "")
        lines.append(f"- {bid}：{b.get('name', bid)}（类型={kind}，模型={model or '—'}）")
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run(transport="stdio")
