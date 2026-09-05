"""真实 MCP Servers 装配：从 ``.env`` 读取凭据，用 MCPToolAdapter 接入外部开源工具。

支持的 stdio MCP Server（npx 按需下载，首次启动需联网；已安装则直连入口秒起）::

    filesystem  @modelcontextprotocol/server-filesystem    文件系统（白名单目录）
    tavily      tavily-mcp                                 实时网络搜索（TAVILY_API_KEY）
    github      @modelcontextprotocol/server-github        仓库/Issue/PR（GITHUB_PERSONAL_ACCESS_TOKEN）
    weather     @tristau/openweathermap-mcp --apikey       天气查询（OPENWEATHERMAP_API_KEY）
    browser     @playwright/mcp --headless                 浏览器自动化（网页打开/填表/点按/截图）

内建本地工具（agent_engine.ToolAgent，source=None 常驻，零子进程）::

    http_get / http_post     任意 REST API 万能接口（标准库 urllib）
    db_query / db_execute    SQLite 业务记忆库（标准库 sqlite3，写操作进 HITL 审批）

用法::

    python mcp_servers.py                       # 全部可用 server：连接 + 注册 + 列出工具
    python mcp_servers.py filesystem            # 只接文件系统
    python mcp_servers.py all --call tavily-search --args '{"query": "深圳今天天气"}'
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.mcp_adapter import MCPToolAdapter
from synapse_agent import ToolRegistry

ENV_PATH = Path(__file__).resolve().parents[1] / ".env"


# ============================================================================
# MCP 启动命令解析：优先离线直连 npx 缓存入口，绕开 npx 进程转发问题
# （实测 npx 在 Windows 沙箱下启动子进程后 stdio 握手无响应，直接 node 跑包入口即秒连）
# ============================================================================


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
    """MCP server 启动命令：npx 缓存或全局安装命中 → node 直连入口（离线秒起）；未命中 → npx 联网兜底。"""
    node = shutil.which("node")
    entry = _npx_cache_entry(pkg)
    if not entry and node:
        global_dir = Path(shutil.which("node")).resolve().parent / "node_modules"
        entry = _pkg_entry(global_dir / pkg)
    if node and entry:
        print(f"[mcp] {pkg} → 直连已安装入口 {entry}")
        return [node, str(entry), *args]
    return ["npx", "-y", pkg, *args]


def _resolve_console_script(name: str) -> Optional[str]:
    """定位 Python console script 可执行文件（优先当前解释器环境 venv/Scripts）。

    MCP 客户端（本项目）起子进程时 PATH 通常不含项目 venv，直接写命令名会找不到，
    故优先在 ``sys.executable`` 同级目录找；回退系统 PATH。
    """
    scripts = Path(sys.executable).resolve().parent
    for cand in (scripts / f"{name}.exe", scripts / f"{name}.cmd", scripts / name):
        if cand.is_file():
            return str(cand)
    return shutil.which(name)


# ============================================================================
# .env 读取（简易解析，不引入 python-dotenv）
# ============================================================================


def load_env(path: Path = ENV_PATH) -> Dict[str, str]:
    env: Dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip().strip('"').strip("'")
            # 支持行内注释：`KEY=value   # comment`
            if " #" in value:
                value = value.split(" #")[0].strip()
            env[key.strip()] = value
    return env


# ============================================================================
# Adapter 装配（配置驱动：缺凭据的 server 自动跳过）
# ============================================================================


def build_adapters(env: Dict[str, str], which: str = "all") -> List[MCPToolAdapter]:
    adapters: List[MCPToolAdapter] = []

    if which in ("all", "filesystem"):
        # 白名单目录优先；ALLOW_LIST 为空且 ROOT=unrestricted 时放开全盘
        dirs = [d.strip() for d in env.get("MCP_FILESYSTEM_ALLOW_LIST", "").split(";") if d.strip()]
        if not dirs and env.get("MCP_FILESYSTEM_ROOT", "").strip().lower() == "unrestricted":
            roots = [f"{d}:\\" for d in "CDEFGH" if Path(f"{d}:\\").exists()] if os.name == "nt" else ["/"]
            dirs = roots
        existing = [d for d in dirs if Path(d).is_dir()]
        if dirs and not existing:
            print(f"[filesystem] 目录均不存在（{dirs}），跳过该 server；请在 .env 配置本机存在的目录")
        elif existing:
            adapters.append(MCPToolAdapter(
                _mcp_cmd("@modelcontextprotocol/server-filesystem", existing),
                name="filesystem",
            ))

    if which in ("all", "disk"):
        # 磁盘占用只读分析（disk-cleaner-mcp，第三方）：有界只读扫描，替代
        # "用 powershell/code_exec 反复试错扫盘"（2026-09-04：C 盘扫描 39 步的根因）。
        # ⚠ 该包依赖 mcp 1.x（FastMCP），与主 venv 的 mcp>=2 冲突，故装在独立
        # venv `.venv-disk`（与 .venv-comfy 同样的隔离惯例）。缺失则自动跳过。
        _disk_py = Path(__file__).resolve().parents[1] / ".venv-disk" / (
            "Scripts/python.exe" if os.name == "nt" else "bin/python")
        if _disk_py.is_file():
            adapters.append(MCPToolAdapter(
                [str(_disk_py), "-m", "disk_cleaner_mcp"],
                name="disk", timeout=120.0,  # 大目录扫描慢
            ))
        elif which == "disk":
            print("[mcp:disk] .venv-disk 不存在，跳过（pip install 后可启用）")

    if which in ("all", "tavily") and env.get("TAVILY_API_KEY"):
        adapters.append(MCPToolAdapter(
            _mcp_cmd("tavily-mcp", []),
            name="tavily",
            env={**os.environ, "TAVILY_API_KEY": env["TAVILY_API_KEY"]},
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
        # 浏览器自动化（Playwright 官方 MCP）：打开网页/填表/点按/截图
        # 显式 --browser chromium 用 Playwright 自带的 chromium（默认找系统 Chrome）
        adapters.append(MCPToolAdapter(
            _mcp_cmd("@playwright/mcp", ["--headless", "--browser", "chromium"]),
            name="browser",
            timeout=120.0,  # 页面加载/JS 执行慢（大页面/懒加载），加大 SDK 读超时防误判
        ))

    if which in ("all", "context7"):
        # 实时库文档（Context7，@upstash/context7-mcp）：按库名拉最新官方文档注入上下文，
        # 解决模型知识过期（免 key；可选 CONTEXT7_API_KEY 提高免费限额）
        adapters.append(MCPToolAdapter(
            _mcp_cmd("@upstash/context7-mcp", []),
            name="context7",
        ))

    if which in ("all", "fetch"):
        # 网页正文提取（Fetch，官方 Python 版）：HTML → 干净 Markdown。
        # 走 uvx 隔离环境（uvx mcp-server-fetch），与主 venv 的 mcp 2.x 互不污染——
        # 官方包 mcp-server-fetch 依赖 mcp<2，装进主 venv 会把 mcp 降回 1.x 拖垮项目
        # （mcp_adapter 的 streamable_http_client、comfy-mcp 均要 mcp>=2）。
        # uvx 解析优先绝对路径（_resolve_console_script 先找 .venv/Scripts/uvx.exe 再 PATH），
        # 避免 server 子进程 PATH 不含 venv 时 shutil.which 找不到；timeout 加大防 uvx
        # 首次拉包冷启动（下载 mcp-server-fetch 到隔离 env）握手超时。
        uvx = _resolve_console_script("uvx")
        if uvx:
            adapters.append(MCPToolAdapter([uvx, "mcp-server-fetch"], name="fetch", timeout=60.0))
        else:
            print("[fetch] 未找到 uvx（建议 .venv/Scripts/pip install uv），跳过该 server")

    # 生图不再走独立 MCP server（2026-08-29 统一）：image_gen 收编为主代理内建工具
    #（tools_builtin.image_gen，async + to_thread 防阻塞事件循环），配置仍单一源自
    # models.json 的 purpose:image 条目（image_config 适配层）。

    if which in ("all", "comfyui"):
        # ComfyUI 官方第一方 MCP（comfy-mcp，stdio）：**生图主路径**——
        # 用户只说需求，智能体用这里的工具自行搭建并运行工作流：
        #   server_info  环境探活 → search_templates/get_template/fetch_template 取基础工作流
        #                （或 nodes 内省节点 + search_models 列 checkpoint/LoRA 从零拼）
        #   → upload_file 传输入图（img2img/参考图）→ validate_workflow 预检
        #   → run_workflow 提交 → job 查进度 → fetch_outputs 取生成图。
        # 不再有「写死默认后端 + 固定工作流」的旧模式（default_image_model 已移除）。
        # 官方方案 https://docs.comfy.org/agent-tools/mcp ：本地连接无 URL，
        # 客户端起 comfy-mcp 子进程走 stdio，读真实本地安装（含自定义节点与 LoRA）。
        #
        # 官方接入方式（https://docs.comfy.org/agent-tools/mcp）：comfy-mcp 与
        # comfy-cli 装在**同一环境**。2026-08-31 起统一进主 .venv（mcp 已升 2.x，
        # 适配层同步迁移 streamable_http_client，见 mcp_adapter.py），废弃
        # .venv-comfy 隔离 venv。解析：env 覆盖 > _resolve_console_script——
        # 后者优先 sys.executable 同级，统一 venv 后正是正确落点（官方要求
        # COMFY_BIN 传绝对路径，因客户端子进程 PATH 不含 venv Scripts）。
        comfy_mcp = env.get("COMFY_MCP_BIN") or _resolve_console_script("comfy-mcp")
        comfy_bin = env.get("COMFY_BIN") or _resolve_console_script("comfy")
        # 容错优先于崩溃：comfy_mcp/comfy 解析可能为 None（未安装/未配置），
        # 直接 Path(None).is_file() 会抛 TypeError，且此段位于 start() 的
        # 逐-server try/except 之外——一旦 comfyui 组启用，None 会拖垮整套
        # MCP 启动而不是给出可读的「缺失」提示。故先判 None、再判路径文件性。
        if not comfy_mcp:
            print("[comfyui] 未找到 comfy-mcp（未安装或 COMFY_MCP_BIN 未配置），跳过该 server"
                  f"；安装：.venv/Scripts/python.exe -m pip install comfy-mcp")
        elif not Path(comfy_mcp).is_file():
            print(f"[comfyui] comfy-mcp 路径不存在（{comfy_mcp}），跳过该 server；请检查 COMFY_MCP_BIN")
        elif not comfy_bin:
            # comfy-mcp 需与 comfy-cli 同环境才能定位本地安装；缺 comfy 时若把
            # str(None) 当 COMFY_BIN 传给子进程，会得到坏路径 "None"，工具调用必失败。
            print("[comfyui] 未找到 comfy（comfy-cli），跳过该 server"
                  f"；comfy-mcp 需与 comfy-cli 装在同一环境，或设 COMFY_BIN")
        else:
            # COMFY_BIN 必传：MCP 客户端起子进程时 PATH 不含 comfy 所在 venv，
            # 不指绝对路径会导致工具调用找不到 comfy 命令（官方文档明确要求）。
            #
            # 白名单：comfy-mcp 共 24 个工具，全量注入会把 wire schema 撑大、
            # ~89k 字符（实测），压垮缓存命中率与弱模型选择质量。此处只注入「搭建并运行
            # 工作流」所需的链路；管理类（launch/stop/update/install_node/switch_version/
            # get_logs）、云端付费通道（partner_*）与 discover/which 等辅助不注入——
            # 需要时改本清单或设 COMFY_MCP_TOOLS 环境变量即可（连接仍是全量）。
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
            ))

    if which in ("all", "a2a"):
        # A2A 委派工具（生态内 agent 互操作）：主代理经此 MCP 调远程/同机其他 agent
        a2a_server = Path(__file__).resolve().parent / "mcp_a2a_server.py"
        adapters.append(MCPToolAdapter(
            [sys.executable, str(a2a_server)],
            name="a2a",
            timeout=200.0,
        ))

    # 自定义/插件 MCP servers：唯一事实源 = mcp.json（连接器中心 P0）。
    # 旧 plugins_mcp.json（Agent Plugins 1.0）在 mcp_config.load_mcp 首次读取时
    # 自动迁移并入，此文件保留作回滚备份。enabled=false 的条目跳过构建。
    # include_tools 白名单在此生效（替代旧的 COMFY_MCP_TOOLS 仅 comfyui 的做法）。
    try:
        from app import mcp_config
        for sname, entry in mcp_config.load_mcp().items():
            if not entry.get("enabled", True):
                continue
            try:
                aname = mcp_config.adapter_name(sname, entry.get("source", "custom"))
                adapters.append(MCPToolAdapter(name=aname, **mcp_config.build_adapter_kwargs(entry)))
            except Exception:  # noqa: BLE001 - 单个自定义 MCP 失败不阻断其余
                pass
    except Exception:  # noqa: BLE001 - 清单读取失败不阻断内置 adapters
        pass

    return adapters


# Agent Plugins 1.0 导入的 stdio MCP 声明文件（可配置，测试隔离用）
_PLUGINS_MCP_FILE = Path(__file__).resolve().parents[1] / "plugins_mcp.json"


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


# ============================================================================
# 主流程：连接 → 注册 → 列出/调用
# ============================================================================


async def main() -> None:
    args = sys.argv[1:]
    which = "all"
    call_tool: Optional[str] = None
    call_args: Dict[str, object] = {}
    if args and args[0] in ("all", "filesystem", "tavily", "github", "weather"):
        which = args.pop(0)
    if "--call" in args:
        idx = args.index("--call")
        call_tool = args[idx + 1]
        if "--args" in args:
            call_args = json.loads(args[args.index("--args") + 1])

    env = load_env()
    adapters = build_adapters(env, which)
    if not adapters:
        print("⚠️  没有可用 server：请检查 .env 中的凭据配置")
        return

    registry = ToolRegistry()
    print(f"=== 连接 {len(adapters)} 个 MCP Server（stdio · npx 首次启动需下载）===")

    async with open_adapters(adapters):
        for adapter in adapters:
            try:
                names = adapter.register_to_synapse(registry)
                info = adapter._server_info
                print(f"\n[{adapter.name}] {info.get('name', '?')} v{info.get('version', '?')}")
                print(f"    注册 {len(names)} 个工具: {names}")
            except Exception as exc:  # noqa: BLE001 - 单个 server 失败不影响整体
                print(f"\n[{adapter.name}] 连接/注册失败: {type(exc).__name__}: {exc}")

        # 调用演示
        if call_tool:
            print(f"\n=== 调用 {call_tool} {call_args} ===")
            result = await registry.acall_with(call_tool, call_args)
            if result.ok:
                print("OK:", json.dumps(result.result, ensure_ascii=False, indent=2)[:2000])
            else:
                print("ERROR:", result.error)
        else:
            print("\n=== 全部已注册工具 ===")
            for spec in registry.list_tools():
                print(f"  · {spec.name} — {spec.description[:60]}")


if __name__ == "__main__":
    asyncio.run(main())
