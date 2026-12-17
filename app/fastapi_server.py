"""AxiomSynapse FastAPI 服务入口（原生路由，无 legacy Handler / Adapter 兼容层）。"""
import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from app.infra.ws_manager import bus, ws_manager

import app.bootstrap
app.bootstrap.init()
from app.bootstrap import (  # noqa: E402
    AppContext, get_context,
    HOST, PORT, WEB_DIR, _static_ctype,
)
from app.app_paths import GEN_DIR  # noqa: E402

from app.api import (  # noqa: E402
    artifacts as api_artifacts,
    chat as api_chat,
    files as api_files,
    mcp as api_mcp,
    memory as api_memory,
    models as api_models,
    observability as api_observability,
    sessions as api_sessions,
    skills as api_skills,
    session_recovery as api_session_recovery,
    snapshots as api_snapshots,
)
from app.api.health import router as health_router  # noqa: E402

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    bus.init(asyncio.get_running_loop())
    logger.info("[ws] 事件总线已初始化")
    import threading
    def _boot_agent():
        from app.bootstrap import ensure_agent
        _err = ensure_agent()
        logger.info(f"[boot] ensure_agent -> {'ok' if not _err else _err}")
    threading.Thread(target=_boot_agent, daemon=True).start()
    try:
        yield
    finally:
        logger.info("[server] shutting down…")

from app.config import get_config
_security_cfg = get_config().security

_docs_url = "/api/docs" if _security_cfg.enable_docs else None

app = FastAPI(
    title="AxiomSynapse",
    docs_url=_docs_url,
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(TrustedHostMiddleware, allowed_hosts=_security_cfg.allowed_hosts_list)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_security_cfg.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

logger.info(
    "[security] CORS origins: %s, allowed_hosts: %s, docs: %s",
    _security_cfg.cors_origins_list,
    _security_cfg.allowed_hosts_list,
    "on" if _security_cfg.enable_docs else "off",
)

@app.middleware("http")
async def request_timing(request: Request, call_next):
    import uuid
    req_id = uuid.uuid4().hex[:12]
    request.state.request_id = req_id
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as e:
        elapsed = (time.perf_counter() - start) * 1000
        if e.__class__.__name__ == "EndOfStream" or "EndOfStream" in str(type(e).__name__):
            logger.debug(f"[req] {request.method} {request.url.path} "
                         f"{elapsed:.0f}ms client disconnected (SSE)",
                         extra={"request_id": req_id})
            from starlette.responses import Response
            return Response(status_code=204)
        logger.error(f"[req] {request.method} {request.url.path} "
                     f"{elapsed:.0f}ms ERROR: {e}", extra={"request_id": req_id})
        raise
    elapsed = (time.perf_counter() - start) * 1000
    response.headers["X-Response-Time"] = f"{elapsed:.1f}ms"
    if not request.url.path.startswith("/assets/") and \
            not request.url.path.startswith("/api/chat"):
        if elapsed > 2000:
            logger.warning(f"[req] SLOW {request.method} {request.url.path} "
                           f"{elapsed:.0f}ms status={response.status_code}")
        else:
            logger.debug(f"[req] {request.method} {request.url.path} "
                         f"{elapsed:.0f}ms status={response.status_code}")
    return response

_AUTH_WHITELIST = {
    "/api/health",
    "/api/health/live",
    "/api/health/ready",
    "/api/docs",
    "/openapi.json",
    "/redoc",
}

@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/") or path in _AUTH_WHITELIST:
        return await call_next(request)

    from app.infra.http_utils import allow_request, get_auth_ctx
    limit = int(_security_cfg.rate_limit_per_minute)
    try:
        ctx = await get_auth_ctx(request)
        if not allow_request(f"principal:{ctx.user_id}", limit):
            return JSONResponse({"ok": False, "error": "请求过于频繁"}, status_code=429,
                                headers={"Retry-After": str(60 - int(time.time()) % 60)})
    except HTTPException as exc:
        return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code, headers=exc.headers)
    return await call_next(request)

@app.exception_handler(404)
async def not_found_handler(request: Request, exc):
    if request.url.path.startswith("/api/"):
        logger.debug(f"[404] {request.method} {request.url.path}")
        return JSONResponse(
            {"ok": False, "error": "not found", "path": request.url.path},
            status_code=404)
    from fastapi.responses import FileResponse
    index = WEB_DIR / "index.html"
    if index.is_file():
        return FileResponse(index)
    return JSONResponse({"ok": False, "error": "not found"}, status_code=404)

@app.exception_handler(500)
async def server_error_handler(request: Request, exc):
    logger.error(f"[500] {request.method} {request.url.path}: "
                 f"{type(exc).__name__}: {exc}")
    return JSONResponse(
        {"ok": False, "error": "internal server error",
         "detail": str(exc)[:200]},
        status_code=500)

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc):
    logger.error(f"[500] {request.method} {request.url.path}: "
                 f"{type(exc).__name__}: {exc}", exc_info=True)
    return JSONResponse(
        {"ok": False, "error": "internal server error",
         "type": type(exc).__name__},
        status_code=500)

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if exc.status_code >= 500:
        logger.error(f"[http] {exc.status_code} {request.method} "
                     f"{request.url.path}: {exc.detail}")
    elif exc.status_code >= 400:
        logger.warning(f"[http] {exc.status_code} {request.method} "
                       f"{request.url.path}: {exc.detail}")
    return JSONResponse(
        {"ok": False, "error": str(exc.detail),
         "status_code": exc.status_code},
        status_code=exc.status_code,
        headers=getattr(exc, "headers", None),
    )

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    from app.infra.http_utils import authenticate_websocket
    try:
        ctx = await authenticate_websocket(websocket)
        if ctx.user_role != "admin":
            raise HTTPException(403, "此连接需要管理员权限")
    except HTTPException:
        await websocket.close(code=1008)
        return
    conn_id = await ws_manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                await ws_manager._send(conn_id,
                                       {"type": "error", "error": "invalid JSON"})
                continue
            await ws_manager.handle_message(conn_id, message)
    except WebSocketDisconnect:
        ws_manager.disconnect(conn_id)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[ws] connection error: {e}")
        ws_manager.disconnect(conn_id)

app.include_router(health_router)

_GET_EXACT = {
    "/api/health": api_observability.handle_health_stats,
    "/api/skills": api_skills.handle_skills_list,
    "/api/mcp": api_mcp.handle_mcp_list,
    "/api/tools": api_chat.handle_tools,
    "/api/models": api_models.handle_models,
    "/api/models-config": api_models.handle_models_config_get,
    "/api/service-keys": api_models.handle_service_keys_get,
    "/api/settings": api_models.handle_settings_get,
    "/api/image-config": api_models.handle_image_config_get,
    "/api/browse": api_files.handle_browse,
    "/api/file/read": api_files.handle_file_read,
    "/api/git/diff": api_files.handle_git_diff,
    "/api/trace": api_chat.handle_trace,
    "/api/memory/brief": api_memory.handle_memory_brief,
    "/api/artifacts": api_artifacts.handle_list,
    "/api/program": api_chat.handle_program,
    "/api/memories": api_memory.handle_memories_get,
    "/api/feedback": api_memory.handle_feedback_get,
    "/api/sessions": api_sessions.handle_sessions_list,
    "/api/sessions/interrupted": api_session_recovery.handle_list_interrupted,
    "/api/logs": api_observability.handle_runtime_logs,
    "/api/context/stats": api_observability.handle_context_stats,
    "/api/tool-locks": api_observability.handle_tool_locks,
    "/api/snapshots": api_snapshots.handle_snapshots_list,
}
for _p, _h in _GET_EXACT.items():
    app.add_api_route(_p, _h, methods=["GET"])

app.add_api_route("/api/skills/{name}", api_skills.handle_skill_detail, methods=["GET"])
app.add_api_route("/api/artifacts/file/{aid}", api_artifacts.handle_file, methods=["GET"])
app.add_api_route("/artifacts/{rest:path}", api_observability.handle_artifacts_static, methods=["GET"])

_POST_EXACT = {
    "/api/clear": api_chat.handle_clear,
    "/api/chat": api_chat.handle_chat,
    "/api/resume": api_chat.handle_resume,
    "/api/stop": api_chat.handle_stop,
    "/api/groups": api_chat.handle_groups,
    "/api/memory/brief": api_memory.handle_memory_brief_post,
    "/api/memory/brief/regen": api_memory.handle_memory_brief_regen,
    "/api/settings": api_models.handle_settings_post,
    "/api/memories": api_memory.handle_memories_post,
    "/api/feedback": api_memory.handle_feedback_post,
    "/api/memory/synthesize": api_memory.handle_synthesize_post,
    "/api/memory/retract": api_memory.handle_memory_retract,
    "/api/memory/reinstate": api_memory.handle_memory_reinstate,
    "/api/memory/rebuild-links": api_memory.handle_memory_rebuild_links,
    "/api/sessions": api_sessions.handle_session_save,
    "/api/models-config": api_models.handle_models_config_post,
    "/api/service-keys": api_models.handle_service_keys_post,
    "/api/models/discover": api_models.handle_models_discover,
    "/api/models/test": api_models.handle_models_test,
    "/api/image-config": api_models.handle_image_config_post,
    "/api/browse": api_files.handle_browse_post,
    "/api/file/write": api_files.handle_file_write,
    "/api/terminal/run": api_files.handle_terminal_run,
    "/api/skills": api_skills.handle_skill_create,
    "/api/skills/import": api_skills.handle_skill_import,
    "/api/mcp": api_mcp.handle_mcp_add,
    "/api/mcp/toggle": api_mcp.handle_mcp_toggle,
    "/api/program": api_chat.handle_program_post,
    "/api/snapshots/restore": api_snapshots.handle_snapshot_restore,
    "/api/client-log": api_observability.handle_client_log,
}
for _p, _h in _POST_EXACT.items():
    app.add_api_route(_p, _h, methods=["POST"])

app.add_api_route("/api/upload", api_files.handle_upload, methods=["POST"])
app.add_api_route("/api/skills/{name}", api_skills.handle_skill_update, methods=["POST"])
app.add_api_route("/api/sessions/{name}/recover", api_session_recovery.handle_recover_session, methods=["POST"])
app.add_api_route("/api/sessions/{name}/discard", api_session_recovery.handle_discard_session, methods=["POST"])

_DELETE_EXACT = {
    "/api/mcp": api_mcp.handle_mcp_delete,
    "/api/image-config": api_models.handle_image_config_delete,
    "/api/models-config": api_models.handle_models_config_delete,
    "/api/memories": api_memory.handle_memories_delete,
}
for _p, _h in _DELETE_EXACT.items():
    app.add_api_route(_p, _h, methods=["DELETE"])

app.add_api_route("/api/skills/{name}", api_skills.handle_skill_delete, methods=["DELETE"])
app.add_api_route("/api/sessions/{name}", api_sessions.handle_session_delete, methods=["DELETE"])
app.add_api_route("/api/artifacts/{aid}", api_artifacts.handle_delete, methods=["DELETE"])

@app.get("/{path:path}")
async def serve_static(request: Request, path: str):
    if path.startswith("generated/"):
        gfile = (GEN_DIR / path[len("generated/"):]).resolve()
        if GEN_DIR.resolve() not in gfile.parents and gfile != GEN_DIR.resolve():
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if not gfile.is_file():
            return JSONResponse({"error": "not found"}, status_code=404)
        return FileResponse(gfile, media_type=_static_ctype(gfile),
                            headers={"Cache-Control": "no-store"})
    if path in ("", "index.html"):
        file = WEB_DIR / "index.html"
    else:
        file = (WEB_DIR / path).resolve()
        if WEB_DIR.resolve() not in file.parents and file != WEB_DIR.resolve():
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if not file.is_file():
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

    ctype = _static_ctype(file)
    is_hashed_asset = path.startswith("assets/") and "-" in file.stem
    if is_hashed_asset:
        headers = {"Cache-Control": "public, max-age=31536000, immutable"}
    else:
        headers = {"Cache-Control": "no-store, no-cache, must-revalidate"}
    return FileResponse(file, media_type=ctype, headers=headers)

if __name__ == "__main__":
    import uvicorn
    from app.models.models_config import (
        configured_default_base_url, configured_default_model)
    from app.bootstrap import AGENT_STARTED, run_async

    print(f"✦ AxiomSynapse Console (FastAPI) → http://{HOST}:{PORT}")
    model_line = configured_default_model() or "(未配置 default_model)"
    base_line = configured_default_base_url() or "-"
    print(f"  model = {model_line} · base = {base_line}")
    print(f"  API docs → http://{HOST}:{PORT}/api/docs")
    print("  Agent 引擎懒启动：首次 /api/chat 时连接 MCP Servers…")

    def _global_exception_handler(loop, context):
        exc = context.get("exception")
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return
        loop.default_exception_handler(context)

    _loop = asyncio.new_event_loop()
    _loop.set_exception_handler(_global_exception_handler)
    asyncio.set_event_loop(_loop)

    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")

