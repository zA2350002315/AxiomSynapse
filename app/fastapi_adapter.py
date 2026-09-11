"""FastAPI 适配器：把 FastAPI Request 包装成兼容旧 http.server Handler 的对象。

handler 逻辑（api_*.py）零改动——它们调用 h._json()、h._sse_chat()、h.rfile 等，
适配器全部兼容。SSE 走 queue + StreamingResponse，文件下载走 Response。
"""
import json
from app.state_schema import sp
import queue
import threading
import uuid
from typing import Optional

from fastapi import Request
from fastapi.responses import Response, StreamingResponse
import logging

logger = logging.getLogger(__name__)


class _ClientGone(Exception):
    """客户端断开：SSE 写入失败时抛出，触发取消 agent 任务。"""


class _Wfile:
    """兼容 http.server wfile：SSE 模式写队列，下载模式收集 body。"""

    def __init__(self, adapter: "HandlerAdapter"):
        self._a = adapter

    def write(self, data: bytes):
        if self._a._client_gone:
            raise ConnectionAbortedError("client disconnected")
        if self._a._sse_mode:
            self._a._sse_queue.put(data)
        else:
            self._a._body += data

    def flush(self):
        pass


class _Rfile:
    """兼容 http.server rfile：从已加载的请求体读取。"""

    def __init__(self, data: bytes):
        self._data = data
        self._pos = 0

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk


class HandlerAdapter:
    """FastAPI Request → 旧 Handler 接口适配器。

    用法::
        adapter = HandlerAdapter(request, svc, host, port, self_ips, a2a_token)
        await adapter.load_body()
        # 绑定旧 Handler 的 SSE/辅助方法（零代码复制）
        adapter.bind_handler_methods(Handler)
        # 在线程中跑 handler：api_chat.handle_chat(adapter, body)
        response = adapter.build_response()
    """

    def __init__(self, request: Request, svc, host: str, port: int,
                 self_ips: set, a2a_token: str):
        self.request = request
        self.svc = svc
        self._host = host
        self._port = port
        self._self_ips = self_ips
        self._a2a_token = a2a_token
        self.request_id = uuid.uuid4().hex[:16]
        # 包含 query string：legacy handler 从 self.path.split("?") 解析参数
        self.path = request.url.path + ("?" + request.url.query if request.url.query else "")
        self.headers = request.headers
        self.client_address = (
            (request.client.host, request.client.port) if request.client else ("", 0)
        )

        # 响应状态
        self._response: Optional[tuple] = None  # ("raw", code, body, ctype)
        self._status = 200
        self._resp_headers: dict = {}
        self._body = b""
        self._headers_sent = False
        self._sse_mode = False
        self._client_gone = False

        # SSE 队列
        self._sse_queue: "queue.Queue[bytes]" = queue.Queue()
        self.wfile = _Wfile(self)

        # 请求体
        self._body_bytes = b""

    async def load_body(self):
        """加载请求体（必须在 handler 运行前调用）。"""
        self._body_bytes = await self.request.body()

    @property
    def rfile(self) -> _Rfile:
        return _Rfile(self._body_bytes)

    # ---------- 旧 Handler 兼容方法 ----------

    def _init_request(self):
        pass  # __init__ 已完成

    def log_message(self, *args):
        pass  # 静默访问日志

    def _json(self, code: int, data: dict):
        try:
            payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            logger.info(f"[adapter] _json 序列化失败: {exc} | data={repr(data)[:200]}")
            payload = json.dumps(
                {"error": "响应序列化失败", "detail": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False,
            ).encode("utf-8")
            code = 500
        self._response = ("raw", code, payload, "application/json; charset=utf-8")

    def _success(self, data=None, **extra):
        resp = {"ok": True, "request_id": self.request_id}
        if data is not None:
            resp["data"] = data
        resp.update(extra)
        self._json(200, resp)

    def _error(self, code: int, message: str, error_code: str = "UNKNOWN_ERROR",
               details: dict = None):
        resp = {
            "ok": False, "error": message, "error_code": error_code,
            "message": message, "request_id": self.request_id,
        }
        if details:
            resp["details"] = details
        self._json(code, resp)

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8",
              no_cache: bool = False):
        self._response = ("raw", code, body, ctype)
        if no_cache:
            self._resp_headers["Cache-Control"] = "no-store, no-cache, must-revalidate"

    def send_response(self, code: int):
        self._status = code
        self._resp_headers = {}
        self._body = b""
        self._headers_sent = False
        self._sse_mode = False

    def send_header(self, key: str, value):
        self._resp_headers[key] = str(value)

    def end_headers(self):
        self._headers_sent = True
        ctype = self._resp_headers.get("Content-Type", "")
        self._sse_mode = "text/event-stream" in ctype

    def _read_body(self) -> dict:
        try:
            return json.loads(self._body_bytes.decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"bad request: {exc}") from exc

    # ---------- 鉴权（与旧 Handler 逻辑一致） ----------

    def _check_a2a_bearer(self) -> bool:
        tok = self._a2a_token
        if not tok:
            return True
        return self.headers.get("Authorization", "") == f"Bearer {tok}"

    def _is_local(self) -> bool:
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1", self._host):
            return True
        if self._host in ("0.0.0.0", ""):
            return ip in self._self_ips
        return False

    def _web_ok(self) -> bool:
        if self._is_local():
            return True
        return self._check_a2a_bearer()

    # ---------- 绑定旧 Handler 方法（SSE / workdir / flatten 等） ----------

    # 需要从旧 Handler 绑定的方法白名单（SSE / workdir / flatten 等基础设施）
    _BIND_WHITELIST = frozenset({
        "_sse_chat", "_sse_cached_result", "_sse_a2a", "_sse_subscribe",
        "_sse_log", "_sse_frame", "_flatten_msg",
        "_current_workdir", "_set_workdir", "_persist_env_key",
    })

    def bind_handler_methods(self, HandlerClass):
        """把旧 Handler 的白名单方法绑定到本适配器，零代码复制。

        staticmethod 直接赋值（不传 self），实例方法绑定到 self。
        """
        import types
        for name in self._BIND_WHITELIST:
            raw = HandlerClass.__dict__.get(name)
            if raw is None:
                continue
            if isinstance(raw, staticmethod):
                setattr(self, name, raw.__func__)
            elif isinstance(raw, types.FunctionType):
                setattr(self, name, raw.__get__(self, HandlerAdapter))
            else:
                setattr(self, name, raw)

    # ---------- 构建 FastAPI 响应 ----------

    def build_response(self, handler_thread: Optional[threading.Thread] = None) -> Response:
        """handler 执行完毕后调用，构建 FastAPI 响应。

        SSE 模式：返回 StreamingResponse，从队列读取帧。
        普通模式：返回 Response / JSONResponse。
        """
        headers = {"X-Request-ID": self.request_id}
        headers.update(self._resp_headers)

        if self._sse_mode:
            return self._build_sse_response(handler_thread)

        if self._response:
            _, code, body, ctype = self._response
            return Response(content=body, status_code=code, media_type=ctype, headers=headers)

        if self._headers_sent and self._body:
            return Response(content=self._body, status_code=self._status, headers=headers)

        return Response(
            content=json.dumps({"ok": True, "request_id": self.request_id}),
            media_type="application/json; charset=utf-8",
            headers=headers,
        )

    def _build_sse_response(self, handler_thread: Optional[threading.Thread]) -> StreamingResponse:
        """SSE 流式响应：generator 从队列读取帧，handler 在后台线程写队列。"""
        q = self._sse_queue
        headers = {"X-Request-ID": self.request_id}
        headers.update(self._resp_headers)

        def gen():
            try:
                while True:
                    try:
                        chunk = q.get(timeout=0.1)
                        yield chunk
                    except queue.Empty:
                        if handler_thread and not handler_thread.is_alive() and q.empty():
                            break
                        if handler_thread is None and q.empty():
                            break
            except GeneratorExit:
                # 客户端断开：标记 _client_gone，让 handler 侧 wfile.write 抛异常
                self._client_gone = True
            except (ConnectionResetError, BrokenPipeError, OSError):
                # 客户端强制断开连接（刷新页面、关闭标签页等），正常现象，静默处理
                self._client_gone = True

        ctype = self._resp_headers.get("Content-Type", "text/event-stream; charset=utf-8")
        return StreamingResponse(gen(), media_type=ctype, headers=headers)


# ============================================================================
# 新式路由依赖：鉴权 + AppContext 注入（去 Handler 化，2026-09-11）
# ============================================================================

def get_auth_ctx(request: Request):
    """FastAPI 依赖：鉴权（本机免 token，外部需 Bearer）+ 注入 AppContext。

    新签名 handler 用法::

        async def durable_list_tasks(request: Request,
                                     ctx: AppContext = Depends(get_auth_ctx)):
            ...
    """
    from app.bootstrap import get_context
    from fastapi import HTTPException

    ctx = get_context()
    ip = request.client.host if request.client else ""
    is_local = ip in ("127.0.0.1", "::1", ctx.host) or (
        ctx.host in ("0.0.0.0", "") and ip in ctx.self_ips)
    if not is_local:
        tok = ctx.a2a_token
        if tok and request.headers.get("Authorization", "") != f"Bearer {tok}":
            raise HTTPException(
                status_code=401,
                detail={"error": "缺少或错误的 Web Token",
                        "hint": "非本机访问需 Authorization: Bearer <SA_A2A_TOKEN>"},
            )
    return ctx
