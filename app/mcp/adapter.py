"""MCPToolAdapter — 官方 mcp SDK 客户端，将 stdio / Streamable HTTP MCP Server 的工具动态接入 AxiomSynapse ToolRegistry。

实现基于官方 ``mcp`` SDK（ClientSession + stdio_client / streamablehttp_client），不再手写 JSON-RPC 协议。
对外接口与旧版保持一致：``initialize()`` / ``close()`` / ``list_tools()`` /
``call_tool()`` / ``register_to_synapse()``，上层（agent_engine / mcp_servers）零改动。

两种传输模式（2026-08-28 起）::

    MCPToolAdapter(command=["npx", "-y", "@modelcontextprotocol/server-filesystem", "/tmp"])  # stdio 子进程
    MCPToolAdapter(url="http://host:port/mcp")                                               # Streamable HTTP（常驻 HTTP MCP 服务）

运行 Demo::

    python mcp_adapter.py            # 客户端模式：启动 mock MCP Server 子进程并完整演示
    python mcp_adapter.py --mcp-server   # 子进程模式：作为 mock stdio MCP Server 运行（官方 MCPServer）
"""
from __future__ import annotations

import asyncio
from app.services.state_schema import sp
import base64
import os
import shutil
import sys

import importlib.metadata as _im
from dataclasses import dataclass
from pathlib import Path


from typing import Any, Dict, List, Optional, Union

import httpx2
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import (  # mcp 2.x：旧 streamablehttp_client 已移除
    create_mcp_http_client,
    streamable_http_client,
)
import logging

logger = logging.getLogger(__name__)
from mcp.server.mcpserver import Image, MCPServer

# 版本护栏：本适配层按 mcp 2.x 编写（FastMCP→MCPServer、字段 snake_case、
# read_timeout_seconds 收 float、streamable_http_client yield 二元组）。
# requirements.txt 已声明 mcp>=2；若环境被降级（pip 副作用），此处立刻给出
# 可读报错——否则失败会延迟到深层 import/请求时才炸，极难定位（2026-09-03 事故）。
try:
    _mcp_v = _im.version("mcp")
    if int(_mcp_v.split(".")[0]) < 2:
        raise RuntimeError(
            f"mcp SDK 版本不匹配：已安装 {_mcp_v}，本适配层需 mcp>=2（comfy-mcp 亦要求 "
            f"mcp>=2,<3）。修复：.venv/Scripts/python.exe -m pip install 'mcp==2.1.1'")
except RuntimeError:
    raise
except Exception:  # noqa: BLE001 - 版本探测失败不阻断启动
    pass

from synapse_agent import SynapseError, ToolRegistry
from synapse_agent.keys import TOOL_CALL_KEY
import logging

# ============================================================================
# 适配器层异常与结果包装
# ============================================================================


class MCPRPCError(SynapseError):
    """MCP 传输层错误（RPC error / 超时 / 协议异常）。"""


class MCPToolError(SynapseError):
    """MCP 工具执行层错误（服务端 isError=true）。"""


@dataclass
class MCPToolResult:
    """MCP tools/call 返回的标准包装（文本 / 图片 / 结构化数据）。"""

    content: List[Dict[str, Any]]
    is_error: bool = False
    structured: Any = None

    def text(self) -> str:
        parts = [c.get("text", "") for c in self.content if c.get("type") == "text"]
        return "\n".join(parts)

    def to_dict(self) -> Dict[str, Any]:
        """转换为可安全 JSON 序列化的 Dict（供 ToolRegistry 的 result 使用）。

        mcp 2.x：ImageContent 字段 mimeType → mime_type；对外键名保持
        "mimeType" 不变（消费方为测试与前端展示）。
        """
        return {
            "is_error": self.is_error,
            "text": self.text(),
            "images": [
                {
                    "mimeType": c.get("mime_type") or c.get("mimeType"),
                    "data_len": len(c.get("data", "")),
                }
                for c in self.content if c.get("type") == "image"
            ],
            "structured": self.structured,
        }


# ============================================================================
# stdio MCP 客户端适配器（官方 mcp SDK）
# ============================================================================


class MCPToolAdapter:
    """MCP Server 客户端（stdio / Streamable HTTP 双传输）：握手 → tools/list → 动态注册 → tools/call 透传。

    用法::

        # stdio 子进程模式（原有用法，完全兼容）
        adapter = MCPToolAdapter(command=["npx", "-y", "@modelcontextprotocol/server-filesystem", "/tmp"])
        # Streamable HTTP 模式（常驻 HTTP MCP 服务）
        adapter = MCPToolAdapter(url="http://host:port/mcp", name="remote", timeout=200.0)
        async with adapter:
            names = adapter.register_to_synapse(registry)   # 自动注册全部 MCP 工具
            result = await registry.acall("read_file", path="/tmp/x.txt")
    """

    def __init__(
        self,
        command: Union[str, List[str], None] = None,
        *,
        url: Optional[str] = None,
        name: str = "",
        timeout: float = 60.0,
        env: Optional[Dict[str, str]] = None,
        cwd: Optional[str] = None,
        include_tools: Optional[List[str]] = None,
        sensitive_tools: Optional[List[str]] = None,
        sensitive_all: bool = False,
        tool_prefix: str = "",
    ) -> None:
        """``include_tools``：只注册白名单内的工具（None=全量）。

        大工具面 MCP（如官方 comfy-mcp 39 个工具）全量注入会把 wire schema 从
        ~28k 撑到 ~89k 字符，直接压垮 prompt 缓存命中率与弱模型选择质量；
        连接仍拉全量清单，仅注册阶段过滤——用不到的工具不进上下文。

        ``sensitive_tools`` / ``sensitive_all``（2026-09-11 Bug4）：自定义 MCP
        的写操作（如用户自接的数据库写入工具）不在硬编码 DEFAULT_SENSITIVE 里，
        default 审批模式下不会挂起。经 mcp.json 显式标记：
        ``"sensitive_tools": ["db_insert", ...]`` 或 ``"sensitive_all": true``
        （整 server 全部工具视为敏感）；实际生效名以注册成功的为准。
        """
        self._include: Optional[List[str]] = list(include_tools) if include_tools else None
        self._sensitive_tools: set = {str(t) for t in sensitive_tools} if sensitive_tools else set()
        self.sensitive_all: bool = bool(sensitive_all)
        self._tool_prefix: str = tool_prefix or ""
        # 最近一次注册后实际应标记为敏感的工具名（由 effective_sensitive_names 计算，
        # 引擎据此维护 self.sensitive；含 sensitive_all 展开结果）
        self.sensitive_applied: set = set()
        # 传输模式二选一：url（Streamable HTTP，常驻服务）或 command（stdio 子进程）
        if not url and not command:
            raise ValueError("command 与 url 必须二选一")
        if url and command:
            raise ValueError("command 与 url 只能二选一")
        self._url: Optional[str] = None
        self._cmd: Optional[List[str]] = None
        if url:
            self._url = str(url).strip()
            if not self._url.startswith(("http://", "https://")):
                raise ValueError(f"url 必须是 http(s) 地址: {self._url}")
        else:
            if isinstance(command, str):
                command = command.split()
            if not command:
                raise ValueError("command 不能为空")
            self._cmd = self._resolve_npx(list(command))
        if not name:
            name = "mcp-http" if self._url else "mcp-stdio"
        self.name = name
        self.timeout = timeout
        self._env = env
        self._cwd = cwd
        self._session: Optional[ClientSession] = None
        self._client_ctx: Any = None   # stdio_client / streamablehttp_client 上下文管理器
        self._session_ctx: Any = None  # ClientSession 上下文管理器
        self._http_client: Any = None  # streamable HTTP 模式自建 httpx client
        self._errlog = None            # stdio 模式子进程 stderr 文件句柄（initialize 失败时 close 兜底关闭）
        self._tools: Dict[str, Dict[str, Any]] = {}
        self._server_info: Dict[str, Any] = {}
        self._initialized = False

    # ---------- 生命周期 ----------

    @staticmethod
    def _resolve_npx(cmd: List[str]) -> List[str]:
        """Windows 兼容：``npx`` 是 .cmd 脚本，无法被 CreateProcess 直接执行，
        解析为 ``node <npm>/bin/npx-cli.js`` 完整路径。"""
        if os.name != "nt" or not cmd or cmd[0] != "npx":
            return cmd
        node = shutil.which("node")
        if not node:
            return cmd
        npx_js = Path(node).resolve().parent / "node_modules" / "npm" / "bin" / "npx-cli.js"
        if npx_js.exists():
            return [node, str(npx_js), *cmd[1:]]
        return cmd

    async def __aenter__(self) -> "MCPToolAdapter":
        return await self.initialize()

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.close()

    async def initialize(self) -> "MCPToolAdapter":
        """建连（stdio 子进程或 Streamable HTTP）→ 官方 SDK 握手（initialize + tools/list）。
        失败时自动重试一次（间隔 2s），解决 filesystem MCP 冷启动超时问题。
        """
        if self._initialized:
            return self
        last_exc: Exception | None = None
        for attempt in (1, 2):
            try:
                return await self._initialize_once()
            except Exception as exc:
                last_exc = exc
                if attempt < 2:
                    logger.warning("[mcp:%s] 第%d次启动失败，2s后重试: %s", self.name, attempt, exc)
                    await asyncio.sleep(2)
        raise last_exc  # type: ignore[misc]

    async def _initialize_once(self) -> "MCPToolAdapter":
        try:
            if self._url:
                # Streamable HTTP 模式：常驻服务（任意 Streamable HTTP MCP），无子进程生命周期。
                # mcp 2.x：streamable_http_client 不再收 timeout、只 yield (read, write)
                # 二元组；超时经自建 http client 传入，且传入的 client 由调用方负责
                # 关闭（见 close() 的 _http_client.aclose）。
                self._http_client = create_mcp_http_client(
                    timeout=httpx2.Timeout(max(self.timeout, 30.0))
                )
                self._client_ctx = streamable_http_client(
                    self._url, http_client=self._http_client
                )
                read, write = await self._client_ctx.__aenter__()
            else:
                # stdio 模式：启动子进程（env 全量继承 + 覆盖）
                env = dict(os.environ)
                if self._env:
                    env.update(self._env)
                params = StdioServerParameters(
                    command=self._cmd[0],
                    args=self._cmd[1:],
                    env=env,
                    cwd=self._cwd,
                )
                # pythonw.exe 无控制台，sys.stderr 可能为 None，必须显式传 errlog
                # 否则 server 子进程 stderr 写入失败会导致进程异常退出
                # 按 adapter 名分文件，避免多 server 日志交错；超过 1MB 做一代轮转
                # （现文件改名 .log.1 后新建，旧 .1 覆盖）——总占用上限约 2MB/adapter，
                # 且不像直接 unlink 那样丢掉全部历史。轮转失败（句柄占用/权限）退回
                # 追加写，绝不阻断建连。
                errlog_dir = Path("data")
                errlog_dir.mkdir(parents=True, exist_ok=True)
                errlog_path = errlog_dir / f"mcp_stderr_{self.name}.log"
                if errlog_path.exists() and errlog_path.stat().st_size > 1024 * 1024:
                    rotated = errlog_path.with_name(errlog_path.name + ".1")
                    try:
                        if rotated.exists():
                            rotated.unlink()
                        errlog_path.replace(rotated)
                    except OSError:
                        logger.warning("[mcp:%s] stderr 日志轮转失败，继续追加写入", self.name)
                self._errlog = open(errlog_path, "a", encoding="utf-8")
                self._client_ctx = stdio_client(params, errlog=self._errlog)
                read, write = await self._client_ctx.__aenter__()
            # 以下握手 / tools/list / call_tool 两种传输完全复用
            self._session_ctx = ClientSession(read, write, read_timeout_seconds=max(self.timeout, 60.0))
            self._session = await self._session_ctx.__aenter__()
            init = await self._session.initialize()
            self._server_info = {
                "name": getattr(init.server_info, "name", ""),
                "version": getattr(init.server_info, "version", ""),
            }
            listed = await self._session.list_tools()
            wanted = set(self._include) if self._include else None
            self._tools = {
                t.name: {
                    "name": t.name,
                    "description": t.description or "",
                    "inputSchema": t.input_schema or {},
                    "annotations": (t.annotations.model_dump(by_alias=True, exclude_none=True)
                                    if getattr(t, "annotations", None) is not None else {}),
                }
                for t in listed.tools
                if wanted is None or t.name in wanted
            }
            if wanted is not None:
                missing = sorted(wanted - set(self._tools))
                if missing:
                    logger.info(f"[mcp:{self.name}] 白名单中未找到工具: {missing}")
            self._initialized = True
            return self
        except asyncio.TimeoutError as exc:
            await self.close()
            raise MCPRPCError(f"MCP request 'initialize' 超时（>{self.timeout}s）") from exc
        except BaseException as exc:  # noqa: BLE001 - 统一包装为可读错误
            # 控制流信号不是 MCP 故障：必须原样穿透。否则 Ctrl+C 触发的
            # KeyboardInterrupt（以及 SystemExit）会被包装成 MCPRPCError，
            # 表现为「Ctrl+C 杀不掉进程」。CancelledError 仍按原逻辑归类为连接中断。
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            await self.close()
            if isinstance(exc, MCPRPCError):
                raise
            detail = f"{type(exc).__name__}: {exc}"
            lowered = detail.lower()
            if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or "closed" in lowered:
                detail = "连接超时/关闭（server 无响应或已退出）"
            elif self._url and (
                isinstance(exc, asyncio.CancelledError)
                or "connect" in lowered or "refused" in lowered or "10061" in detail
            ):
                # Streamable HTTP 连不上时 task group 取消 scope，裸 CancelledError
                # 无信息量——归类为「服务未启动」并带上 url（真外层取消场景极少且
                # 异常仍会向上抛，只是文案更可读）。
                detail = f"HTTP 连接失败（服务未启动？）：{self._url}"
            raise MCPRPCError(f"MCP initialize 失败: {detail}") from exc

    async def close(self) -> None:
        """关闭官方 SDK 会话与子进程（幂等）。CancelledError 也要吞——stdio_client
        关闭时 task group 取消异常属正常流程。"""
        for cm_name in ("_session_ctx", "_client_ctx"):
            cm = getattr(self, cm_name)
            if cm is not None:
                try:
                    await cm.__aexit__(None, None, None)
                except BaseException:  # noqa: BLE001 - 含 CancelledError（task group 取消）
                    pass
            setattr(self, cm_name, None)
        hc = getattr(self, "_http_client", None)
        if hc is not None:
            try:
                await hc.aclose()  # mcp 2.x：调用方自建的 http client 由调用方关闭
            except BaseException:  # noqa: BLE001
                pass
        self._http_client = None
        self._session = None
        self._initialized = False
        # 关闭 stderr 日志文件
        errlog = getattr(self, "_errlog", None)
        if errlog is not None:
            try:
                errlog.close()
            except Exception as e:
                    logger.warning("操作失败: %s", e)
            self._errlog = None

    async def reconnect(self) -> bool:
        # Reconnect after runtime crash: close old connection, then re-initialize.
        # Used by dead-group auto-recovery. On success, caller re-registers tools
        # and clears failure counters.
        try:
            await self.close()
            await self.initialize()
            logger.info(f"[mcp:{self.name}] reconnect OK, {len(self._tools)} tools restored")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[mcp:{self.name}] reconnect failed: {type(exc).__name__}: {exc}")
            return False

    def is_alive(self) -> bool:
        # Connection alive (initialized and session non-null).
        return self._initialized and self._session is not None

    # ---------- 工具查询 / 调用 ----------

    async def list_tools(self) -> List[Dict[str, Any]]:
        """返回服务端工具清单（含 name / description / inputSchema）。"""
        return [dict(t) for t in self._tools.values()]

    async def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> MCPToolResult:
        """透传调用 MCP 工具，返回标准包装结果（不抛工具执行错误，is_error 标记）。"""
        if name not in self._tools:
            raise MCPRPCError(f"未知 MCP 工具 '{name}'（可用: {sorted(self._tools)}）")
        if self._session is None:
            # 文案须含 transport closed 特征：死组分类器（_is_transport_failure）
            # 据此把"重连窗口/已关闭"期间的调用计入传输故障，组保持下线直至恢复，
            # 而不是被当成普通业务错误反复空转（2026-09-11 Bug5）
            raise MCPRPCError("MCP 连接不可用（transport closed：server 已关闭或重连中）")
        from jsonschema import Draft202012Validator
        schema = self._tools[name].get("inputSchema") or {}
        issue = next(Draft202012Validator(schema).iter_errors(arguments or {}), None)
        if issue is not None:
            path = ".".join(str(part) for part in issue.path) or "arguments"
            return MCPToolResult(is_error=True, content=[{
                "type": "text", "text": f"参数校验失败（MCP {name}.{path}）：{issue.message}"}])
        # 独立调用超时（2026-09-11）：不能只依赖 ClientSession 的 read_timeout——
        # server 半开/死锁时 read_timeout 口径依赖 SDK 实现，且 node 级超时触发后
        # 无法表达"取消这次 RPC"。wait_for 到点会 cancel 底层调用，异常归类为
        # 传输层故障（_is_transport_failure 命中 "timeout"），死组检测据此下线+重连。
        # 超时口径与握手一致（timeout 下限 30s；comfyui 这类慢工具用 timeout=300）。
        call_timeout = max(float(self.timeout), 15.0)
        try:
            result = await asyncio.wait_for(
                self._session.call_tool(name, arguments or {}),
                timeout=call_timeout,
            )
        except MCPRPCError:
            raise
        except asyncio.TimeoutError as exc:
            # wait_for 取消底层调用后，MCP SDK 的 pending request 状态可能损坏，
            # 导致后续调用同一 session 永久挂起。立即销毁 session，让死组检测+重连建新的。
            try:
                if self._session is not None:
                    await self._session.close()
            except Exception as e:
                    logger.warning("操作失败: %s", e)
            self._session = None
            self._initialized = False
            raise MCPRPCError(
                f"MCP tool '{name}' 调用超时（>{call_timeout:.0f}s，session 已销毁待重连）"
            ) from exc
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {exc}"
            # 参数不匹配类失败（服务端 rejected / TypeError）必须回传正确 schema——
            # 否则模型只能对着裸 "TypeError" 瞎猜重试 → 死循环（2026-09-03 实测：
            # fetch_template 被传成 template= 而正确是 name=，模型复读 6 轮）。
            schema = (self._tools.get(name) or {}).get("inputSchema") or {}
            props = list((schema.get("properties") or {}).keys())
            _low = detail.lower()
            if props and any(k in _low for k in (
                    "typeerror", "keyword", "argument", "rejected", "missing",
                    "required", "unexpected")):
                required = (schema.get("required") or [])
                detail += (f"。「{name}」的正确参数：{props}"
                           + (f"（必填：{required}）" if required else "")
                           + "——请用这些参数名重试")
            raise MCPRPCError(f"MCP tool '{name}' 调用失败: {detail}") from exc
        content: List[Dict[str, Any]] = []
        for c in result.content:
            if hasattr(c, "model_dump"):
                content.append(c.model_dump())
            elif isinstance(c, dict):
                content.append(c)
            else:
                # 兜底：非结构化原始文本（如 comfy-mcp 偶发失败返回 raw str 而非 Content 对象）
                # 包装成标准 text content 避免 AttributeError: 'str' has no 'model_dump'
                # 这修复了 get_template/fetch_template 的 TypeError 崩溃（session 记录里的 34414/34416 就是这个错）
                content.append({"type": "text", "text": str(c)})
        return MCPToolResult(
            content=content,
            is_error=bool(getattr(result, "isError", False)),
            structured=getattr(result, "structuredContent", None),
        )

    # ---------- 动态注册到 AxiomSynapse ----------

    def register_to_synapse(self, registry: ToolRegistry) -> List[str]:
        """把拉取到的全部 MCP 工具注册进 ToolRegistry，返回注册的工具名列表。

        同名跳过：本地内建工具（source=None）优先——MCP server 同名工具（如
        filesystem 的 edit_file 撞内建 edit_file）跳过注册即可；曾因抛
        SynapseError 导致整个 server 被容错跳过、平白丢失该 server 全部工具。
        """
        adapter = self
        names: List[str] = []
        skipped: List[str] = []
        registered = {s.name for s in registry.list_tools()}
        pfx = self._tool_prefix
        for tname, spec in self._tools.items():
            reg_name = f"{pfx}{tname}" if pfx else tname
            if reg_name in registered:
                skipped.append(reg_name)
                continue
            input_schema = spec.get("inputSchema", {}) or {}

            async def _invoke(_name: str = tname, **kwargs: Any) -> Dict[str, Any]:
                result = await adapter.call_tool(_name, kwargs)
                if result.is_error:
                    raise MCPToolError(result.text() or f"MCP 工具 '{_name}' 返回错误")
                return result.to_dict()

            registry.register(
                _invoke,
                name=reg_name,
                description=spec.get("description", "") or f"MCP 工具 {tname}",
                schema=input_schema,
                source=self.name,
                read_only=(spec.get("annotations") or {}).get("readOnlyHint"),
                source_version=self._server_info.get("version") or None,
                priority=0,  # 所有工具平等，模型根据场景自己判断
            )
            names.append(reg_name)
        if skipped:
            logger.info(f"[mcp:{self.name}] 跳过与内建工具同名的 MCP 工具: {skipped}")
        # 敏感标记实际生效集（2026-09-11 Bug4）：sensitive_all 展开为本次注册的
        # 全部工具，再与 sensitive_tools 取并集；只保留真正注册成功的名字
        # （撞名跳过/白名单过滤掉的不算）。引擎据此更新 self.sensitive。
        _want = set(self._sensitive_tools)
        if self.sensitive_all:
            _want |= set(names)
        self.sensitive_applied = _want & set(names)
        return names


# ============================================================================
# Mock MCP Server（官方 MCPServer 实现，stdio）—— 供 Demo 与测试使用
# ============================================================================


def mock_stdio_server() -> None:
    """mock stdio MCP Server（官方 MCPServer）：echo / add / cat_image 三个工具。

    用法::

        python mcp_adapter.py --mcp-server
    """
    mcp = MCPServer("mock-stdio-server")

    @mcp.tool()
    def echo(message: str) -> str:
        """回显输入文本。"""
        return f"[echo] {message}"

    @mcp.tool()
    def add(a: float, b: float) -> str:
        """两数相加并返回结果。"""
        return f"{a + b:g}"

    _PNG_BYTES = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )

    @mcp.tool()
    def cat_image() -> Image:
        """返回一张 1x1 像素的 PNG 图片（演示 image content 解析）。"""
        return Image(data=_PNG_BYTES, format="png")

    mcp.run(transport="stdio")


# ============================================================================
# Demo：启动 mock MCP Server → MCPToolAdapter 自动注册 → AxiomSynapse tool_executor 调用
# ============================================================================
if __name__ == "__main__":

    async def main() -> None:
        registry = ToolRegistry()
        # 子进程启动 mock MCP Server（本文件 --mcp-server 模式）
        adapter = MCPToolAdapter(
            command=[sys.executable, os.path.abspath(__file__), "--mcp-server"],
            name="mock-stdio",
        )

        print("=" * 64)
        print("MCPToolAdapter Demo（官方 mcp SDK）：stdio MCP Server 工具接入 AxiomSynapse")
        print("=" * 64)

        async with adapter:
            server_info = adapter._server_info
            tools = await adapter.list_tools()
            print(f"\n[1] MCP Server 握手成功: {server_info.get('name')} v{server_info.get('version')}")
            print(f"    自动拉取工具清单: {[t['name'] for t in tools]}")

            print("\n[2] 动态注册到 ToolRegistry（JSON Schema 自动映射为参数校验）")
            registered = adapter.register_to_synapse(registry)
            for spec in registry.list_tools():
                print(f"    - {spec.name}: {spec.description}")

            # ---- AxiomSynapse 图：tool_executor 节点调用 MCP 工具 ----
            from synapse_agent import SynapseGraph, SynapseState

            app = SynapseGraph(state_schema=SynapseState)

            @app.node("tool_executor")
            async def tool_executor(state: SynapseState) -> SynapseState:
                call = sp.get(state, TOOL_CALL_KEY)
                result = await registry.acall_with(call["action"], call["args"])
                if result.ok:
                    sp.set(state, "tool_result", result.result)
                    state.final_output = result.result
                else:
                    state.error = result.error
                return state

            app.set_entry_point("tool_executor")

            print("\n[3] SynapseGraph tool_executor 节点异步调用 MCP 工具")
            for action, args in [
                ("echo", {"message": "hello from AxiomSynapse"}),
                ("add", {"a": 2, "b": 3}),
                ("cat_image", {}),
            ]:
                state = SynapseState(
                    thread_id="mcp-demo",
                    messages=[{"role": "user", "content": "调用工具"}],
                    scratchpad={"tool_call": {"action": action, "args": args}},
                )
                final = await app.run(state)
                if final.error:
                    print(f"    ✗ {action}({args}) -> ERROR: {final.error}")
                else:
                    out = final.final_output
                    if action == "cat_image":
                        print(f"    ✓ {action}() -> images={out['images']} (text={out['text']!r})")
                    else:
                        print(f"    ✓ {action}({args}) -> {out['text']}")

        print("\n[4] 生命周期：async with 退出，MCP 子进程已干净关闭")

    if "--mcp-server" in sys.argv:
        mock_stdio_server()  # 子进程模式
    else:
        asyncio.run(main())
