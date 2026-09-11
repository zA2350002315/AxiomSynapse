"""AxiomSynapse FastAPI 服务入口。

用适配器把旧 http.server Handler 接口套进 FastAPI 路由，handler 逻辑零改动。
SSE 走 queue + StreamingResponse，普通响应走 Response，静态文件 SPA 回退。

运行::
    python -m app.fastapi_server   # http://127.0.0.1:8765
"""
import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import Response, JSONResponse

from app.ws_manager import bus, ws_manager

# 全局状态从 bootstrap.py 导入（统一初始化入口）
import app.bootstrap
app.bootstrap.init()
from app.bootstrap import (
    AppContext, get_context,
    AGENT, HOST, PORT, _SELF_IPS, SA_A2A_TOKEN, WEB_DIR,
    _SVC, _static_ctype, run_async,
)
# 遗留 HTTP 服务器实现从 legacy_server.py 导入（DEPRECATED）
from app.legacy_server import (
    Handler,
    _GET_ROUTES, _GET_PREFIX, _POST_ROUTES, _POST_PREFIX,
    _DELETE_ROUTES, _DELETE_PREFIX, _POST_ALLOWED,
    serve_artifacts_static,
)
# API 模块
from app import api_chat, api_models, api_files, api_a2a, api_skills
from app import api_sessions, api_artifacts, api_mcp, api_market
from app.fastapi_adapter import HandlerAdapter
from app.collaboration_v2.api import router as collab_v2_router

WELL_KNOWN_PATHS = {"/.well-known/agent-card.json", "/.well-known/agent.json"}


# ============================================================================
# 中间件：GZip 压缩 / 可信 Host / 请求计时 / 请求日志
# ============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动/关闭生命周期（替代 deprecated on_event）。"""
    bus.init(asyncio.get_running_loop())
    logger.info("[ws] 事件总线已初始化")
    yield
    logger.info("[server] shutting down…")


app = FastAPI(title="AxiomSynapse", docs_url="/api/docs", redoc_url=None, lifespan=lifespan)

# 中间件顺序：最外层先执行。TrustedHost → GZip → CORS → 计时
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["*"])
app.add_middleware(GZipMiddleware, minimum_size=1024)  # >1KB 才压缩
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_timing(request: Request, call_next):
    """请求计时 + 完整请求日志（慢请求 >2s 标记 warning）。"""
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as e:
        elapsed = (time.perf_counter() - start) * 1000
        logger.error(f"[req] {request.method} {request.url.path} {elapsed:.0f}ms ERROR: {e}")
        raise
    elapsed = (time.perf_counter() - start) * 1000
    response.headers["X-Response-Time"] = f"{elapsed:.1f}ms"
    # 静态文件和 SSE 不记日志（太频繁）
    if not request.url.path.startswith("/assets/") and not request.url.path.startswith("/api/chat"):
        if elapsed > 2000:
            logger.warning(f"[req] SLOW {request.method} {request.url.path} {elapsed:.0f}ms status={response.status_code}")
        else:
            logger.debug(f"[req] {request.method} {request.url.path} {elapsed:.0f}ms status={response.status_code}")
    return response


# ============================================================================
# 全局异常处理器：统一 JSON 错误，不暴露堆栈
# ============================================================================

@app.exception_handler(404)
async def not_found_handler(request: Request, exc):
    if request.url.path.startswith("/api/"):
        logger.debug(f"[404] {request.method} {request.url.path}")
        return JSONResponse({"ok": False, "error": "not found", "path": request.url.path}, status_code=404)
    # 非 API 路径交给 SPA 回退（静态 catch-all 处理）
    from fastapi.responses import FileResponse
    index = WEB_DIR / "index.html"
    if index.is_file():
        return FileResponse(index)
    return JSONResponse({"ok": False, "error": "not found"}, status_code=404)


@app.exception_handler(500)
async def server_error_handler(request: Request, exc):
    logger.error(f"[500] {request.method} {request.url.path}: {type(exc).__name__}: {exc}")
    return JSONResponse(
        {"ok": False, "error": "internal server error", "detail": str(exc)[:200]},
        status_code=500,
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc):
    logger.error(f"[500] {request.method} {request.url.path}: {type(exc).__name__}: {exc}", exc_info=True)
    return JSONResponse(
        {"ok": False, "error": "internal server error", "type": type(exc).__name__},
        status_code=500,
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """HTTPException 统一处理（401/403/422 等）。"""
    if exc.status_code >= 500:
        logger.error(f"[http] {exc.status_code} {request.method} {request.url.path}: {exc.detail}")
    elif exc.status_code >= 400:
        logger.warning(f"[http] {exc.status_code} {request.method} {request.url.path}: {exc.detail}")
    return JSONResponse(
        {"ok": False, "error": str(exc.detail), "status_code": exc.status_code},
        status_code=exc.status_code,
    )


# ============================================================================
# WebSocket 全局事件总线（/ws）——日志实时推送 / HITL 审批 / 多标签页同步 / 主动控制
# ============================================================================


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """WebSocket 端点：服务端主动推送 + 客户端消息处理。

    客户端消息格式::
        {"type":"subscribe","topic":"logs"}
        {"type":"unsubscribe","topic":"hitl"}
        {"type":"broadcast","topic":"sessions","data":{"action":"delete","id":"xxx"}}
        {"type":"stop","thread_id":"xxx"}
        {"type":"hitl_decision","thread_id":"xxx","decision":"approve","note":""}
        {"type":"ping"}

    服务端推送格式::
        {"type":"logs","data":{...},"ts":...}
        {"type":"hitl","data":{...},"ts":...}
        {"type":"agent","data":{...},"ts":...}
        {"type":"sessions","data":{...},"ts":...}  (多标签页同步)
    """
    conn_id = await ws_manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                await ws_manager._send(conn_id, {"type": "error", "error": "invalid JSON"})
                continue
            await ws_manager.handle_message(conn_id, message)
    except WebSocketDisconnect:
        ws_manager.disconnect(conn_id)
    except Exception as e:
        logger.warning(f"[ws] connection error: {e}")
        ws_manager.disconnect(conn_id)


# 注册完整体多智能体协作 v2 API
app.include_router(collab_v2_router)


# ============================================================================
# 本地大模型推理（llama-server 管理）
# ============================================================================
from app.local_llm import get_manager as get_llm_manager

@app.get("/api/local-llm/status")
async def local_llm_status():
    return JSONResponse({"ok": True, "data": get_llm_manager().status()})

@app.get("/api/local-llm/models")
async def local_llm_models():
    return JSONResponse({"ok": True, "data": {"models": get_llm_manager().list_local_models()}})

@app.post("/api/local-llm/download")
async def local_llm_download(request: Request):
    body = await request.json()
    model_id = body.get("model_id", "")
    return JSONResponse({"ok": True, "data": get_llm_manager().download_model(model_id)})

@app.get("/api/local-llm/download-progress")
async def local_llm_download_progress():
    return JSONResponse({"ok": True, "data": get_llm_manager().download_progress()})

@app.post("/api/local-llm/start")
async def local_llm_start(request: Request):
    body = await request.json()
    mgr = get_llm_manager()
    result = await asyncio.to_thread(
        mgr.start,
        body.get("model", ""),
        body.get("port", 18080),
        body.get("n_gpu_layers", -1),
        body.get("n_ctx", 4096),
        body.get("cache_type_k", "f16"),
        body.get("cache_type_v", "f16"),
    )
    return JSONResponse({"ok": result.get("ok", False), "data": result})

@app.post("/api/local-llm/stop")
async def local_llm_stop():
    result = get_llm_manager().stop()
    return JSONResponse({"ok": result.get("ok", False), "data": result})

@app.post("/api/local-llm/models/add")
async def local_llm_add_model(request: Request):
    body = await request.json()
    result = get_llm_manager().add_custom_model(body)
    return JSONResponse({"ok": result.get("ok", False), "data": result})

@app.delete("/api/local-llm/models/{model_id}")
async def local_llm_remove_model(model_id: str):
    result = get_llm_manager().remove_model(model_id)
    return JSONResponse({"ok": result.get("ok", False), "data": result})


def get_ctx() -> AppContext:
    """FastAPI 依赖：注入显式应用上下文（bootstrap 产物的唯一持有者）。"""
    return get_context()


def get_adapter(request: Request, ctx: AppContext = Depends(get_ctx)) -> HandlerAdapter:
    """FastAPI 依赖：创建适配器 + 鉴权（本机免 token，外部需 Bearer）。

    所有路由通过 `adapter: HandlerAdapter = Depends(get_adapter)` 注入，
    鉴权失败自动抛 401，路由内无需重复检查。
    """
    adapter = HandlerAdapter(request, ctx.svc, ctx.host, ctx.port, ctx.self_ips, ctx.a2a_token)
    adapter.bind_handler_methods(Handler)
    if request.url.path not in WELL_KNOWN_PATHS and not adapter._web_ok():
        raise HTTPException(
            status_code=401,
            detail={"error": "缺少或错误的 Web Token",
                    "hint": "非本机访问需 Authorization: Bearer <SA_A2A_TOKEN>"},
        )
    return adapter


async def _run_handler(adapter: HandlerAdapter, fn, args: tuple) -> Response:
    """在线程中运行 handler，自动判断 SSE / 普通响应。

    - handler 调 _json()/_send() → 普通 Response，等线程结束
    - handler 调 send_response+end_headers(Content-Type: text/event-stream) → StreamingResponse
    """
    t = threading.Thread(target=fn, args=args, daemon=True)
    t.start()

    # 轮询响应类型：普通响应设 _response，SSE 设 _sse_mode
    # 1ms 间隔，最多等 10s 确定响应类型（SSE 在方法开头就发头，通常 <10ms）
    for _ in range(10000):
        if adapter._response is not None:
            t.join(timeout=30)  # 普通响应等 handler 收尾
            return adapter.build_response()
        if adapter._sse_mode:
            return adapter.build_response(handler_thread=t)
        if not t.is_alive():
            return adapter.build_response()
        await asyncio.sleep(0.001)

    # 兜底：10s 未确定类型，按 SSE 处理
    return adapter.build_response(handler_thread=t)


# ============================================================================
# GET 路由
# ============================================================================

@app.get("/api/health")
async def health(adapter: HandlerAdapter = Depends(get_adapter)):
    return await _run_handler(adapter, _GET_ROUTES["/api/health"], (adapter,))


# 批量注册 GET 精确路由
for _path, _fn in _GET_ROUTES.items():
    if _path == "/api/health":
        continue  # 已注册

    def _make_get_wrapper(fn):
        async def _wrapper(adapter: HandlerAdapter = Depends(get_adapter)):
            return await _run_handler(adapter, fn, (adapter,))
        return _wrapper

    app.get(_path)(_make_get_wrapper(_fn))


# GET 前缀路由
for _prefix, _fn in _GET_PREFIX:
    def _make_get_prefix_wrapper(fn, prefix):
        async def _wrapper(rest: str, adapter: HandlerAdapter = Depends(get_adapter)):
            return await _run_handler(adapter, fn, (adapter, rest))
        return _wrapper

    # FastAPI 路径参数：/api/skills/{rest} 等
    _route = _prefix.rstrip("/") + "/{rest:path}"
    app.get(_route)(_make_get_prefix_wrapper(_fn, _prefix))


# ============================================================================
# 新式 (request, ctx) 路由 —— 去 HandlerAdapter 试点：durable 域
# （必须在 POST/GET catch-all 之前注册）
# ============================================================================

from app import api_durable

app.add_api_route("/api/durable/tasks", api_durable.durable_list_tasks, methods=["GET"])
app.add_api_route("/api/durable/tasks", api_durable.durable_create_task, methods=["POST"])
app.add_api_route("/api/durable/recover", api_durable.durable_recover, methods=["POST"])
app.add_api_route("/api/durable/tasks/{tail:path}", api_durable.durable_task_route,
                  methods=["GET", "POST", "DELETE"])


# ============================================================================
# POST 路由
# ============================================================================

def _parse_post_body(adapter: HandlerAdapter, request: Request):
    """解析 POST body：JSON / multipart / 空。返回 (body, error_response)。"""
    ctype = request.headers.get("content-type", "")
    if "multipart/form-data" in ctype:
        return None, None
    try:
        body = adapter._read_body()
        return body, None
    except ValueError as exc:
        path = request.url.path
        if path in ("/", "/a2a"):
            return None, JSONResponse(
                {"jsonrpc": "2.0", "id": None,
                 "error": {"code": -32700, "message": f"JSON 解析失败：{exc}"}},
            )
        return None, JSONResponse({"error": str(exc)}, status_code=400)


# 批量注册 POST 精确路由
for _path, _fn in _POST_ROUTES.items():
    def _make_post_wrapper(fn, path):
        async def _wrapper(request: Request, adapter: HandlerAdapter = Depends(get_adapter)):
            await adapter.load_body()
            body, parse_err = _parse_post_body(adapter, request)
            if parse_err:
                return parse_err
            return await _run_handler(adapter, fn, (adapter, body))
        return _wrapper

    app.post(_path)(_make_post_wrapper(_fn, _path))


# POST 前缀路由
for _prefix, _fn in _POST_PREFIX:
    def _make_post_prefix_wrapper(fn, prefix):
        async def _wrapper(request: Request, rest: str, adapter: HandlerAdapter = Depends(get_adapter)):
            await adapter.load_body()
            body, parse_err = _parse_post_body(adapter, request)
            if parse_err:
                return parse_err
            return await _run_handler(adapter, fn, (adapter, body, rest))
        return _wrapper

    _route = _prefix.rstrip("/") + "/{rest:path}"
    app.post(_route)(_make_post_prefix_wrapper(_fn, _prefix))


# 特殊：/api/upload（multipart，直接传 handler）
@app.post("/api/upload")
async def upload(request: Request, adapter: HandlerAdapter = Depends(get_adapter)):
    await adapter.load_body()
    return await _run_handler(adapter, api_files.handle_upload, (adapter,))


# 兜底：未知 POST → 子 Agent 保存（与原 do_POST else 分支一致）
@app.post("/{path:path}")
async def post_fallback(request: Request, adapter: HandlerAdapter = Depends(get_adapter)):
    path = "/" + request.path_params.get("path", "")
    if path.startswith("/api/") or path in ("/", "/a2a"):
        await adapter.load_body()
        body, _ = _parse_post_body(adapter, request)
        return await _run_handler(adapter, api_models.handle_worker_save, (adapter, body))
    return JSONResponse({"error": "not found"}, status_code=404)


# ============================================================================
# DELETE 路由
# ============================================================================

for _path, _fn in _DELETE_ROUTES.items():
    def _make_delete_wrapper(fn):
        async def _wrapper(adapter: HandlerAdapter = Depends(get_adapter)):
            return await _run_handler(adapter, fn, (adapter,))
        return _wrapper

    app.delete(_path)(_make_delete_wrapper(_fn))


for _prefix, _fn in _DELETE_PREFIX:
    def _make_delete_prefix_wrapper(fn):
        async def _wrapper(rest: str, adapter: HandlerAdapter = Depends(get_adapter)):
            return await _run_handler(adapter, fn, (adapter, rest))
        return _wrapper

    _route = _prefix.rstrip("/") + "/{rest:path}"
    app.delete(_route)(_make_delete_prefix_wrapper(_fn))


# ============================================================================
# 静态文件 + SPA 回退（必须最后注册，catch-all）
# ============================================================================

@app.get("/{path:path}")
async def serve_static(request: Request, path: str):
    """静态文件 + SPA 回退（与旧 _serve_static 逻辑一致）。"""
    if path in ("", "index.html"):
        file = WEB_DIR / "index.html"
    else:
        file = (WEB_DIR / path).resolve()
        if WEB_DIR.resolve() not in file.parents and file != WEB_DIR.resolve():
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if not file.is_file():
            # SPA 回退：非 API、非 generated、非 .well-known、末段无扩展名
            last_seg = path.rstrip("/").split("/")[-1]
            if (
                not path.startswith("api/")
                and not path.startswith("generated/")
                and not path.startswith(".well-known/")
                and "." not in last_seg
            ):
                file = WEB_DIR / "index.html"
            else:
                return JSONResponse({"error": "not found"}, status_code=404)

    data = file.read_bytes()
    ctype = _static_ctype(file)
    # 带内容 hash 的 /assets/* 资源可长期缓存（内容变则文件名 hash 变，永不过时）；
    # index.html 等无 hash 文件不缓存，确保每次构建后浏览器自动拉新版本。
    is_hashed_asset = path.startswith("assets/") and "-" in file.stem
    if is_hashed_asset:
        headers = {"Cache-Control": "public, max-age=31536000, immutable"}
    else:
        headers = {"Cache-Control": "no-store, no-cache, must-revalidate"}
    return Response(content=data, media_type=ctype, headers=headers)


# ============================================================================
# 启动
# ============================================================================

if __name__ == "__main__":
    import uvicorn
    from app.models_config import configured_default_base_url, configured_default_model
    from app.scheduler import AutomationScheduler

    print(f"✦ AxiomSynapse Console (FastAPI) → http://{HOST}:{PORT}")
    model_line = configured_default_model() or "(未配置 default_model)"
    base_line = configured_default_base_url() or "-"
    print(f"  model = {model_line} · base = {base_line}")
    print(f"  API docs → http://{HOST}:{PORT}/api/docs")
    print("  Agent 引擎懒启动：首次 /api/chat 时连接 MCP Servers…")

    # 定时任务调度器（与旧 server 一致）
    from app.bootstrap import AGENT_STARTED
    # run_async 已在顶部从 bootstrap.py 导入
    AutomationScheduler(
        get_agent=lambda: AGENT if AGENT_STARTED else None,
        run_async_fn=run_async,
    ).start()

    # 全局异常处理器：忽略客户端断开连接导致的 ConnectionResetError
    # （Windows ProactorEventLoop 在客户端强制断开 SSE/WebSocket 时会抛出此异常）
    import asyncio
    def _global_exception_handler(loop, context):
        exc = context.get("exception")
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return  # 客户端断开连接，正常现象，静默忽略
        # 其他异常按默认方式处理
        loop.default_exception_handler(context)

    # 创建事件循环并设置异常处理器（uvicorn 会复用此循环）
    _loop = asyncio.new_event_loop()
    _loop.set_exception_handler(_global_exception_handler)
    asyncio.set_event_loop(_loop)

    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
