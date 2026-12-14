"""真实 MCP Servers 装配：从 ``.env`` 读取凭据，用 MCPToolAdapter 接入外部开源工具。"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.mcp.adapter import MCPToolAdapter
from synapse_agent import ToolRegistry
import logging

logger = logging.getLogger(__name__)

ENV_PATH = Path(__file__).resolve().parents[2] / ".env"

def _npx_cache_entry(pkg: str) -> Optional[Path]:
    """在 npx 缓存 ``_npx/<hash>/node_modules/<pkg>`` 中查找包入口 js。"""
    cache_root = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "npm-cache" / "_npx"
    if not cache_root.is_dir():
        return None
    for entry in sorted(cache_root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        pkg_dir = entry / "node_modules" / pkg
        target = _pkg_entry(pkg_dir)
        if target:
            return target
    return None

def _pkg_entry(pkg_dir: Path) -> Optional[Path]:
    """从已安装包目录解析入口 js（package.json bin 字段，回退 dist/index.js）。"""
    pkg_json = pkg_dir / "package.json"
    if not pkg_json.is_file():
        return None
    try:
        meta = json.loads(pkg_json.read_text(encoding="utf-8"))
    except Exception:
        return None
    target: Optional[Path] = None
    bin_spec = meta.get("bin")
    if isinstance(bin_spec, str):
        target = pkg_dir / bin_spec
    elif isinstance(bin_spec, dict):
        short = pkg_dir.name  # 包目录名即短名（如 server-filesystem / mcp）
        key = next((k for k in bin_spec if k.split("/")[-1] == short), None) or next(iter(bin_spec))
        target = pkg_dir / bin_spec[key]
    if target and target.is_file():
        return target
    alt = pkg_dir / "dist" / "index.js"  # 找不到 bin 时回退默认入口
    return alt if alt.is_file() else None

def _mcp_cmd(pkg: str, args: List[str]) -> List[str]:
    """MCP server 启动命令：优先全局安装（可控可靠）→ npx 缓存 → npx 联网兜底。"""
    node = shutil.which("node")
    entry = None
    if node:
        global_dir = Path(shutil.which("node")).resolve().parent / "node_modules"
        entry = _pkg_entry(global_dir / pkg)
    if not entry:
        entry = _npx_cache_entry(pkg)
    if node and entry:
        logger.info(f"[mcp] {pkg} → 直连已安装入口 {entry}")
        return [node, str(entry), *args]
    return ["npx", "-y", pkg, *args]

def _resolve_console_script(name: str) -> Optional[str]:
    """定位 Python console script 可执行文件（优先当前解释器环境 venv/Scripts）。"""
    scripts = Path(sys.executable).resolve().parent
    for cand in (scripts / f"{name}.exe", scripts / f"{name}.cmd", scripts / name):
        if cand.is_file():
            return str(cand)
    return shutil.which(name)

def load_env(path: Path = ENV_PATH) -> Dict[str, str]:
    env: Dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip().strip('"').strip("'")
            if " #" in value:
                value = value.split(" #")[0].strip()
            k = key.strip()
            if not value:
                continue  # 空占位=未配置，不覆盖 os.environ 里可能存在的真实凭据
            env[k] = value
    return env

def build_adapters(env: Dict[str, str], which: str = "all") -> List[MCPToolAdapter]:
    adapters: List[MCPToolAdapter] = []

    if which == "filesystem":
        dirs = [d.strip() for d in env.get("MCP_FILESYSTEM_ALLOW_LIST", "").split(";") if d.strip()]
        if not dirs:
            project_root = str(Path(__file__).resolve().parents[2])
            dirs = [project_root]
        existing = [d for d in dirs if Path(d).is_dir()]
        if dirs and not existing:
            logger.info(f"[filesystem] 目录均不存在（{dirs}），跳过该 server；请在 .env 配置本机存在的目录")
        elif existing:
            adapters.append(MCPToolAdapter(
                _mcp_cmd("@modelcontextprotocol/server-filesystem", existing),
                name="filesystem",
                timeout=30.0,
            ))
    if which in ("all", "github") and env.get("GITHUB_PERSONAL_ACCESS_TOKEN"):
        adapters.append(MCPToolAdapter(
            _mcp_cmd("@modelcontextprotocol/server-github", []),
            name="github",
            env={**os.environ, "GITHUB_PERSONAL_ACCESS_TOKEN": env["GITHUB_PERSONAL_ACCESS_TOKEN"]},
        ))

    if which in ("all", "weather") and env.get("OPENWEATHERMAP_API_KEY"):
        adapters.append(MCPToolAdapter(
            _mcp_cmd("@tristau/openweathermap-mcp", ["--apikey", env["OPENWEATHERMAP_API_KEY"]]),
            name="weather",
        ))

    if which in ("all", "browser"):
        adapters.append(MCPToolAdapter(
            _mcp_cmd("@playwright/mcp", ["--headless", "--browser", "chromium"]),
            name="browser",
            timeout=120.0,  # 页面加载/JS 执行慢（大页面/懒加载），加大 SDK 读超时防误判
        ))

    if which in ("all", "context7"):
        adapters.append(MCPToolAdapter(
            _mcp_cmd("@upstash/context7-mcp", []),
            name="context7",
        ))

    if which in ("all", "fetch"):
        uvx = _resolve_console_script("uvx")
        if uvx:
            adapters.append(MCPToolAdapter([uvx, "mcp-server-fetch"], name="fetch", timeout=60.0))
        else:
            logger.info("[fetch] 未找到 uvx（建议 .venv/Scripts/pip install uv），跳过该 server")

    if which in ("all", "comfyui"):
        comfy_mcp = env.get("COMFY_MCP_BIN") or _resolve_console_script("comfy-mcp")
        comfy_bin = env.get("COMFY_BIN") or _resolve_console_script("comfy")
        if not comfy_mcp:
            logger.info("[comfyui] 未找到 comfy-mcp（未安装或 COMFY_MCP_BIN 未配置），跳过该 server"
                  f"；安装：.venv/Scripts/python.exe -m pip install comfy-mcp")
        elif not Path(comfy_mcp).is_file():
            logger.info(f"[comfyui] comfy-mcp 路径不存在（{comfy_mcp}），跳过该 server；请检查 COMFY_MCP_BIN")
        elif not comfy_bin:
            logger.info("[comfyui] 未找到 comfy（comfy-cli），跳过该 server"
                  f"；comfy-mcp 需与 comfy-cli 装在同一环境，或设 COMFY_BIN")
        else:
            comfy_include = [
                g.strip() for g in env.get(
                    "COMFY_MCP_TOOLS",
                    "server_info,search_templates,get_template,fetch_template,run_template,"
                    "generate_image,nodes,node_dependencies,search_models,validate_workflow,"
                    "run_workflow,job,fetch_outputs,system_stats,upload_file,set_workflow_slot,"
                    "list_workflow_slots,vary_workflow",
                ).split(",") if g.strip()
            ]
            adapters.append(MCPToolAdapter(
                [str(comfy_mcp)],
                name="comfyui",
                env={**os.environ, "COMFY_BIN": str(comfy_bin)},
                timeout=300.0,  # 本地出图/等待任务较慢（含排队），放宽读超时
                include_tools=comfy_include,
                tool_prefix="comfyui_",
            ))

    if False and which in ("all", "a2a"):  # A2A 未使用，先禁用避免启动超时刷屏
        a2a_server = Path(__file__).resolve().parents[1] / "mcp_a2a_server.py"
        adapters.append(MCPToolAdapter(
            [sys.executable, str(a2a_server)],
            name="a2a",
            timeout=200.0,
        ))

    try:
        from app.mcp import config as mcp_config
        for sname, entry in mcp_config.load_mcp().items():
            if not entry.get("enabled", True):
                continue
            try:
                aname = mcp_config.adapter_name(sname, entry.get("source", "custom"))
                adapters.append(MCPToolAdapter(name=aname, **mcp_config.build_adapter_kwargs(entry)))
            except Exception as _e:  # noqa: BLE001 - 单个自定义 MCP 失败不阻断其余
                logger.warning(f"[mcp] 自定义连接器 \"{sname}\" 构建失败: {type(_e).__name__}: {_e}")
    except Exception as _e:  # noqa: BLE001 - 清单读取失败不阻断内置 adapters
        logger.warning(f"[mcp] 自定义 MCP 清单读取失败: {type(_e).__name__}: {_e}")

    return adapters

_PLUGINS_MCP_FILE = Path(__file__).resolve().parents[2] / "plugins_mcp.json"

def _plugin_stdio_servers() -> Dict[str, Dict[str, Any]]:
    """读取插件 stdio MCP 声明（无则空 dict；不 import plugin_lib 避免环）。"""
    try:
        data = json.loads(_PLUGINS_MCP_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}

@asynccontextmanager
async def open_adapters(adapters: List[MCPToolAdapter]):
    """批量生命周期管理：全部 initialize，退出时逆序 close。"""
    for adapter in adapters:
        await adapter.initialize()
    try:
        yield
    finally:
        for adapter in reversed(adapters):
            await adapter.close()

async def main() -> None:
    args = sys.argv[1:]
    which = "all"
    call_tool: Optional[str] = None
    call_args: Dict[str, object] = {}
    if args and args[0] in ("all", "filesystem", "github", "weather"):
        which = args.pop(0)
    if "--call" in args:
        idx = args.index("--call")
        call_tool = args[idx + 1]
        if "--args" in args:
            call_args = json.loads(args[args.index("--args") + 1])

    env = load_env()
    adapters = build_adapters(env, which)
    if not adapters:
        logger.info("⚠️  没有可用 server：请检查 .env 中的凭据配置")
        return

    registry = ToolRegistry()
    logger.info(f"=== 连接 {len(adapters)} 个 MCP Server（stdio · npx 首次启动需下载）===")

    async with open_adapters(adapters):
        for adapter in adapters:
            try:
                names = adapter.register_to_synapse(registry)
                info = adapter._server_info
                logger.info(f"\n[{adapter.name}] {info.get('name', '?')} v{info.get('version', '?')}")
                logger.info(f"    注册 {len(names)} 个工具: {names}")
            except Exception as exc:  # noqa: BLE001 - 单个 server 失败不影响整体
                logger.info(f"\n[{adapter.name}] 连接/注册失败: {type(exc).__name__}: {exc}")

        if call_tool:
            logger.info(f"\n=== 调用 {call_tool} {call_args} ===")
            result = await registry.acall_with(call_tool, call_args)
            if result.ok:
                logger.info("OK:", json.dumps(result.result, ensure_ascii=False, indent=2)[:2000])
            else:
                logger.info("ERROR:", result.error)
        else:
            logger.info("\n=== 全部已注册工具 ===")
            for spec in registry.list_tools():
                logger.info(f"  · {spec.name} — {spec.description[:60]}")

if __name__ == "__main__":
    asyncio.run(main())
