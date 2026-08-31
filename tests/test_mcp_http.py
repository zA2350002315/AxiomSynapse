"""MCPToolAdapter Streamable HTTP transport 测试。

2026-08-28 新增：MCPToolAdapter 原本只支持 stdio 子进程传输；为接入
Streamable HTTP 常驻服务（任意 http://host:port/mcp 形态 MCP），补充 url=
模式（mcp SDK streamable HTTP 客户端传输）。

测试策略：不依赖外部服务——子进程启动一个真 MCPServer Streamable HTTP
server（随机端口），客户端 url= 连接，验证握手 / tools/list / tools/call /
register_to_synapse / registry.acall 全链路，与 stdio 模式行为一致。
"""
import asyncio
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.mcp_adapter import MCPToolAdapter, MCPRPCError  # noqa: E402

_ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _loopback_proxied() -> bool:
    """本环境若 HTTP(S)_PROXY 指向 localhost，会把 127.0.0.1 连接也转发到代理，
    导致连不上时收到代理的 HTTP 错误而非真实 TCP 拒绝——此时无法观测到
    'HTTP 连接失败' 友好错误。返回 True 表示存在该拦截。
    （本机实测 HTTP_PROXY=HTTPS_PROXY=http://127.0.0.1:10835）"""
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        v = os.environ.get(k, "")
        if v and ("127.0.0.1" in v or "localhost" in v):
            return True
    return False


_SERVER_SCRIPT = '''
import sys
from mcp.server.mcpserver import MCPServer

port = int(sys.argv[1])
mcp = MCPServer("mock-http-server")

@mcp.tool()
def echo(message: str) -> str:
    """回显输入文本。"""
    return f"[echo] {message}"

@mcp.tool()
def add(a: float, b: float) -> str:
    """两数相加并返回结果。"""
    return f"{a + b:g}"

mcp.run(transport="streamable-http", host="127.0.0.1", port=port)
'''


@pytest.fixture(scope="module")
def http_server():
    """子进程起 MCPServer streamable-http server，端口就绪后 yield url。"""
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-c", _SERVER_SCRIPT, str(port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        cwd=str(_ROOT),
    )
    url = f"http://127.0.0.1:{port}/mcp"
    # 轮询等待 HTTP 服务就绪（最多 20s）：GET 拿到任何 HTTP 响应码（含 4xx/5xx）
    # 都说明 uvicorn 已监听；只有连接层错误（服务未起）才算未就绪。
    import time
    import urllib.request
    deadline = time.time() + 20
    ready = False
    while time.time() < deadline and not ready:
        try:
            urllib.request.urlopen(url, timeout=2)
            ready = True
        except Exception as exc:
            # HTTPError = 服务已在响应（如 405 Method Not Allowed）→ 就绪
            if type(exc).__name__ == "HTTPError":
                ready = True
            else:
                time.sleep(0.5)
    if not ready:
        proc.kill()
        pytest.fail(f"mock HTTP MCP server 未在 20s 内就绪: {url}")
    yield url
    proc.kill()
    proc.wait(timeout=10)


def _run(coro):
    return asyncio.run(coro)


async def _http_full_chain(http_server):
    from synapse_agent import ToolRegistry

    adapter = MCPToolAdapter(url=http_server, name="mock-http", timeout=30.0)
    async with adapter:
        assert adapter._initialized
        assert adapter._server_info.get("name") == "mock-http-server"

        tools = await adapter.list_tools()
        names = {t["name"] for t in tools}
        assert {"echo", "add"} <= names, f"工具清单缺失: {names}"

        # tools/call 透传
        r = await adapter.call_tool("echo", {"message": "hello-http"})
        assert not r.is_error and "[echo] hello-http" in r.text()

        # 注册到 registry 并经 registry.acall 调用（与引擎真实路径一致）
        registry = ToolRegistry()
        registered = adapter.register_to_synapse(registry)
        assert {"echo", "add"} <= set(registered)
        out = await registry.acall("add", a=2, b=3)
        assert out.ok and out.result["text"] == "5"


def test_http_full_chain(http_server):
    """url= 模式全链路：握手 → tools/list → tools/call → 注册 → registry 调用。"""
    _run(_http_full_chain(http_server))


def test_http_connect_refused_friendly_error():
    """服务未启动 → 可读错误（提示检查服务），而非裸异常。

    核心契约：错误必须被包成可读 MCPRPCError（非裸异常/栈）。
    代理拦截 loopback 的环境（HTTP_PROXY 指向 localhost）下，连不上时收到的是
    代理的 HTTP 错误而非真实 TCP 拒绝，无法观测到 'HTTP 连接失败' 文案，
    此时退而验证『错误仍被可读包装』这一核心契约。
    """
    port = _free_port()  # 没有服务监听
    adapter = MCPToolAdapter(url=f"http://127.0.0.1:{port}/mcp", timeout=10.0)
    with pytest.raises(MCPRPCError) as ei:
        _run(adapter.initialize())
    msg = str(ei.value)
    assert "MCP initialize 失败" in msg, f"错误应被可读包装: {msg}"
    if not _loopback_proxied():
        assert "HTTP 连接失败" in msg, f"错误信息应可读: {msg}"


def test_url_command_mutually_exclusive():
    """url 与 command 二选一：都传/都不传/非法协议 → ValueError。"""
    with pytest.raises(ValueError):
        MCPToolAdapter()
    with pytest.raises(ValueError):
        MCPToolAdapter(url="http://x/mcp", command=["echo"])
    with pytest.raises(ValueError):
        MCPToolAdapter(url="ftp://x/mcp")
    a = MCPToolAdapter(url="http://x/mcp")
    assert a.name == "mcp-http" and a._cmd is None
    b = MCPToolAdapter(["echo"])  # stdio 位置传参兼容
    assert b.name == "mcp-stdio" and b._url is None
