"""MCPToolAdapter — 官方 mcp SDK 客户端，将 stdio / Streamable HTTP MCP Server 的工具动态接入 AxiomSynapse ToolRegistry。"""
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
        """转换为可安全 JSON 序列化的 Dict（供 ToolRegistry 的 result 使用）。"""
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

class MCPToolAdapter:
    """MCP Server 客户端（stdio / Streamable HTTP 双传输）：握手 → tools/list → 动态注册 → tools/call 透传。"""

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
        """``include_tools``：只注册白名单内的工具（None=全量）。"""
        self._include: Optional[List[str]] = list(include_tools) if include_tools else None
        self._sensitive_tools: set = {str(t) for t in sensitive_tools} if sensitive_tools else set()
        self.sensitive_all: bool = bool(sensitive_all)
        self._tool_prefix: str = tool_prefix or ""
        self.sensitive_applied: set = set()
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
                self._http_client = create_mcp_http_client(
                    timeout=httpx2.Timeout(max(self.timeout, 30.0))
                )
                self._client_ctx = streamable_http_client(
                    self._url, http_client=self._http_client
                )
                read, write = await self._client_ctx.__aenter__()
            else:
                env = dict(os.environ)
                if self._env:
                    env.update(self._env)
                params = StdioServerParameters(
                    command=self._cmd[0],
                    args=self._cmd[1:],
                    env=env,
                    cwd=self._cwd,
                )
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
        errlog = getattr(self, "_errlog", None)
        if errlog is not None:
            try:
                errlog.close()
            except Exception as e:
                    logger.warning("操作失败: %s", e)
            self._errlog = None

    async def reconnect(self) -> bool:
        try:
            await self.close()
            await self.initialize()
            logger.info(f"[mcp:{self.name}] reconnect OK, {len(self._tools)} tools restored")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[mcp:{self.name}] reconnect failed: {type(exc).__name__}: {exc}")
            return False

    def is_alive(self) -> bool:
        return self._initialized and self._session is not None

    async def list_tools(self) -> List[Dict[str, Any]]:
        """返回服务端工具清单（含 name / description / inputSchema）。"""
        return [dict(t) for t in self._tools.values()]

    async def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> MCPToolResult:
        """透传调用 MCP 工具，返回标准包装结果（不抛工具执行错误，is_error 标记）。"""
        if name not in self._tools:
            raise MCPRPCError(f"未知 MCP 工具 '{name}'（可用: {sorted(self._tools)}）")
        if self._session is None:
            raise MCPRPCError("MCP 连接不可用（transport closed：server 已关闭或重连中）")
        from jsonschema import Draft202012Validator
        schema = self._tools[name].get("inputSchema") or {}
        issue = next(Draft202012Validator(schema).iter_errors(arguments or {}), None)
        if issue is not None:
            path = ".".join(str(part) for part in issue.path) or "arguments"
            return MCPToolResult(is_error=True, content=[{
                "type": "text", "text": f"参数校验失败（MCP {name}.{path}）：{issue.message}"}])
        call_timeout = max(float(self.timeout), 15.0)
        try:
            result = await asyncio.wait_for(
                self._session.call_tool(name, arguments or {}),
                timeout=call_timeout,
            )
        except MCPRPCError:
            raise
        except asyncio.TimeoutError as exc:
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
                content.append({"type": "text", "text": str(c)})
        return MCPToolResult(
            content=content,
            is_error=bool(getattr(result, "isError", False)),
            structured=getattr(result, "structuredContent", None),
        )

    def register_to_synapse(self, registry: ToolRegistry) -> List[str]:
        """把拉取到的全部 MCP 工具注册进 ToolRegistry，返回注册的工具名列表。"""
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
        _want = set(self._sensitive_tools)
        if self.sensitive_all:
            _want |= set(names)
        self.sensitive_applied = _want & set(names)
        return names

def mock_stdio_server() -> None:
    """mock stdio MCP Server（官方 MCPServer）：echo / add / cat_image 三个工具。"""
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

if __name__ == "__main__":

    async def main() -> None:
        registry = ToolRegistry()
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
