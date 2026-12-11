"""AxiomSynapse FastAPI 服务入口（原生路由，无 legacy Handler / Adapter 兼容层）。

运行::
    python -m app.fastapi_server   # http://127.0.0.1:8765
"""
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

from app.ws_manager import bus, ws_manager

# 全局状态从 bootstrap.py 导入（统一初始化入口）
import app.bootstrap
app.bootstrap.init()
from app.bootstrap import (  # noqa: E402
    AppContext, get_context,
    HOST, PORT, WEB_DIR, _static_ctype,
)
from app.app_paths import GEN_DIR  # noqa: E402

# 原生 API 模块（位于 app/api/ 子包）
from app.api import (  # noqa: E402
    a2a as api_a2a,
    artifacts as api_artifacts,
    chat as api_chat,
    eval as api_eval,
    files as api_files,
    market as api_market,
    mcp as api_mcp,
    memory as api_memory,
    models as api_models,
    observability as api_observability,
    security as api_security,
    sessions as api_sessions,
    skills as api_skills,
    session_recovery as api_session_recovery,
)
from app.collaboration_v2.api import router as collab_v2_router  # noqa: E402
from app.api.auth import router as auth_router  # noqa: E402
from app.api.health import router as health_router  # noqa: E402

logger = logging.getLogger(__name__)


# ============================================================================
# 生命周期 / 中间件
# ============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    bus.init(asyncio.get_running_loop())
    logger.info("[ws] 事件总线已初始化")
    # 开机即初始化引擎（否则 ensure_agent 惰性到首个请求，本地模型自动恢复也被推迟）
    import threading
    def _boot_agent():
        from app.bootstrap import ensure_agent
        _err = ensure_agent()
        logger.info(f"[boot] ensure_agent -> {'ok' if not _err else _err}")
    threading.Thread(target=_boot_agent, daemon=True).start()
    # N 卡按需启用 GPU 组件（后台、fail-safe，绝不拖慢启动/影响云端模式）
    def _boot_gpu():
        from app.gpu_runtime import ensure_gpu_runtime
        st = ensure_gpu_runtime(auto=True)
        if st.get('enabled'):
            logger.info(f'[gpu] GPU 加速已启用（{st.get("action")} {st.get("detail")}）')
    threading.Thread(target=_boot_gpu, daemon=True).start()
    from app.scheduler import AutomationScheduler
    import app.bootstrap as bootstrap
    scheduler = AutomationScheduler(
        get_agent=lambda: bootstrap.AGENT if bootstrap.AGENT_STARTED else None,
        run_async_fn=bootstrap.run_async)
    scheduler.start()
    try:
        yield
    finally:
        await asyncio.to_thread(scheduler.stop)
        logger.info("[server] shutting down…")


# 从配置读取安全设置
from app.config import get_config
_security_cfg = get_config().security

# API 文档开关：生产环境可关闭
_docs_url = "/api/docs" if _security_cfg.enable_docs else None

app = FastAPI(
    title="AxiomSynapse",
    docs_url=_docs_url,
    redoc_url=None,
    lifespan=lifespan,
)

# 安全中间件配置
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
    # Prometheus HTTP 请求指标埋点（失败/未启用时静默）
    from app.metrics import record_http_request
    try:
        response = await call_next(request)
        record_http_request(getattr(request.scope.get("route"), "path", "/unmatched"), request.method,
                            response.status_code, time.perf_counter() - start)
    except Exception as e:
        elapsed = (time.perf_counter() - start) * 1000
        # SSE 流式响应客户端断开时 starlette 抛 EndOfStream，不是真错误
        if e.__class__.__name__ == "EndOfStream" or "EndOfStream" in str(type(e).__name__):
            logger.debug(f"[req] {request.method} {request.url.path} "
                         f"{elapsed:.0f}ms client disconnected (SSE)",
                         extra={"request_id": req_id})
            # 返回空响应避免 "No response returned"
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


# ===== JWT 认证白名单（不需要登录就能访问的路径）=====
_AUTH_WHITELIST = [
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/refresh",
    "/api/health",
    "/api/health/live",
    "/api/health/ready",
    "/api/docs",
    "/openapi.json",
    "/redoc",
    "/metrics",
]
_AUTH_RATE_LIMIT_PATHS = {"/api/auth/login", "/api/auth/register", "/api/auth/refresh"}


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """全局 JWT 认证中间件。

    拦截所有 /api/ 请求，白名单路径放行，其他都需要带 Token。
    静态文件（/assets、/artifacts 等）不需要认证。
    """
    path = request.url.path

    # 只保护 /api/ 开头的路径
    if not path.startswith("/api/"):
        return await call_next(request)

    from app.security.limits import allow_request
    limit = int(_security_cfg.rate_limit_per_minute)
    if path in _AUTH_RATE_LIMIT_PATHS:
        limit = min(limit or 10, 10)
        rate_key = f"auth:{getattr(request.client, 'host', 'unknown')}"
    else:
        rate_key = None
    if rate_key and not allow_request(rate_key, limit):
        return JSONResponse({"ok": False, "error": "请求过于频繁"}, status_code=429,
                            headers={"Retry-After": str(60 - int(time.time()) % 60)})

    # 白名单放行
    if path in _AUTH_WHITELIST:
        return await call_next(request)

    from app.http_utils import get_auth_ctx
    try:
        ctx = await get_auth_ctx(request)
        admin_paths = ("/api/security", "/api/mcp", "/api/plugins", "/api/skills",
                       "/api/settings", "/api/models-config", "/api/image-config",
                       "/api/service-keys", "/api/workers", "/api/automations", "/api/graph",
                       "/api/local-llm", "/api/market", "/api/groups", "/api/program",
                       "/api/browse", "/api/upload", "/api/snapshots", "/api/gpu",
                       "/api/eval", "/api/replays", "/api/logs", "/api/rag",
                       "/api/chat", "/api/resume", "/api/stop", "/api/clear",
                       "/api/rollback", "/api/sessions", "/api/artifacts",
                       "/api/durable", "/api/collab", "/api/orchestration",
                       "/api/memory", "/api/memories", "/api/tasks",
                       "/api/search", "/api/feedback", "/api/golden", "/api/trace",
                       "/api/health/detailed", "/api/performance", "/api/context",
                       "/api/tool-locks", "/api/a2a/inbox")
        if any(path == p or path.startswith(p + "/") for p in admin_paths) and ctx.user_role != "admin":
            raise HTTPException(403, "此操作需要管理员权限")
        if not allow_request(f"principal:{ctx.user_id}", limit):
            return JSONResponse({"ok": False, "error": "请求过于频繁"}, status_code=429,
                                headers={"Retry-After": str(60 - int(time.time()) % 60)})
    except HTTPException as exc:
        return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code, headers=exc.headers)
    return await call_next(request)


# ============================================================================
# 全局异常处理器
# ============================================================================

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


# ============================================================================
# Prometheus /metrics 端点（SA_ENABLE_METRICS=0 关闭，返回 404）
# ============================================================================

@app.get("/metrics")
async def prometheus_metrics():
    import os
    if os.environ.get("SA_ENABLE_METRICS", "1") == "0":
        raise HTTPException(status_code=404)
    from app.metrics import get_metrics_collector, PROMETHEUS_AVAILABLE
    collector = get_metrics_collector(enable_prometheus=PROMETHEUS_AVAILABLE)
    body, ctype = collector.generate_metrics()
    return Response(content=body, media_type=ctype)


# ============================================================================
# WebSocket 全局事件总线 /ws
# ============================================================================

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    from app.http_utils import authenticate_websocket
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


app.include_router(collab_v2_router)
app.include_router(auth_router)
app.include_router(health_router)


# ============================================================================
# 本地大模型推理（llama-server 管理）
# ============================================================================

from app.local_llm import get_manager as get_llm_manager  # noqa: E402


@app.get("/api/local-llm/status")
async def local_llm_status():
    return JSONResponse({"ok": True, "data": get_llm_manager().status()})


@app.get("/api/local-llm/models")
async def local_llm_models():
    return JSONResponse({"ok": True, "data": {
        "models": get_llm_manager().list_local_models()}})


@app.post("/api/local-llm/download")
async def local_llm_download(request: Request):
    body = await request.json()
    return JSONResponse({"ok": True, "data": get_llm_manager().download_model(
        body.get("model_id", ""))})


@app.get("/api/local-llm/download-progress")
async def local_llm_download_progress():
    return JSONResponse({"ok": True,
                         "data": get_llm_manager().download_progress()})


@app.post("/api/local-llm/start")
async def local_llm_start(request: Request):
    body = await request.json()
    result = await asyncio.to_thread(
        get_llm_manager().start,
        body.get("model", ""), body.get("port", 18080),
        body.get("n_gpu_layers", -1), body.get("n_ctx", 4096),
        body.get("cache_type_k", os.environ.get("SA_LOCAL_CACHE_K", "q4_0")),
        body.get("cache_type_v", os.environ.get("SA_LOCAL_CACHE_V", "q8_0")),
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


@app.post("/api/local-llm/auto-start")
async def local_llm_set_auto_start(request: Request):
    """设置自动启动开关。"""
    body = await request.json()
    result = get_llm_manager().set_auto_start(
        enabled=body.get("enabled", True),
        idle_timeout_minutes=body.get("idle_timeout_minutes", 30),
    )
    return JSONResponse({"ok": result.get("ok", False), "data": result})


@app.get("/api/local-llm/ensure-started")
async def local_llm_ensure_started():
    """确保服务已启动（懒加载模式：第一次调用时才启动）。"""
    result = get_llm_manager().ensure_started()
    return JSONResponse({"ok": result.get("ok", False), "data": result})


# ============================================================================
# GET 精确路由
# ============================================================================

_GET_EXACT = {
    "/api/health": api_observability.handle_health_stats,
    "/api/skills": api_skills.handle_skills_list,
    "/api/plugins": api_skills.handle_plugins_list,
    "/api/mcp": api_mcp.handle_mcp_list,
    "/api/market": api_market.handle_market_list,
    "/api/tasks": api_memory.handle_tasks,
    "/api/tools": api_chat.handle_tools,
    "/api/models": api_models.handle_models,
    "/api/models-config": api_models.handle_models_config_get,
    "/api/service-keys": api_models.handle_service_keys_get,
    "/api/automations": api_models.handle_automations,
    "/api/settings": api_models.handle_settings_get,
    "/api/workers": api_models.handle_workers_get,
    "/api/image-config": api_models.handle_image_config_get,
    "/api/browse": api_files.handle_browse,
    "/api/trace": api_chat.handle_trace,
    "/api/memory/brief": api_memory.handle_memory_brief,
    "/api/memory/scenes": api_memory.handle_memory_scenes,
    "/api/artifacts": api_artifacts.handle_list,
    "/api/artifacts/categories": api_artifacts.handle_categories,
    "/api/program": api_chat.handle_program,
    "/api/memories": api_memory.handle_memories_get,
    "/api/search": api_memory.handle_search,
    "/api/feedback": api_memory.handle_feedback_get,
    "/api/memory/links": api_memory.handle_memory_links_get,
    "/api/sessions": api_sessions.handle_sessions_list,
    "/api/sessions/interrupted": api_session_recovery.handle_list_interrupted,
    "/api/a2a": api_a2a.handle_a2a_directory_get,
    "/api/a2a/inbox": api_a2a.handle_a2a_inbox_get,
    "/api/rag/documents": api_chat.handle_rag_documents,
    "/api/rag/search": api_chat.handle_rag_search,
    "/api/orchestration/agents": api_chat.handle_orchestration_agents,
    "/api/orchestration/modes": api_chat.handle_orchestration_modes,
    "/api/orchestration/history": api_chat.handle_orchestration_history_list,
    "/api/replays": api_observability.handle_replays,
    "/api/eval/datasets": api_eval.handle_eval_datasets,
    "/api/eval/reports": api_eval.handle_eval_reports,
    "/api/logs": api_observability.handle_runtime_logs,
    "/api/performance": api_observability.handle_performance_status,
    "/api/context/stats": api_observability.handle_context_stats,
    "/api/tool-locks": api_observability.handle_tool_locks,
    "/api/security/rbac": api_security.handle_security_rbac,
    "/api/security/api-keys": api_security.handle_security_api_keys,
    "/api/security/audit": api_security.handle_security_audit,
    "/api/errors/categories": api_observability.handle_error_categories,
    "/api/errors/codes": api_observability.handle_error_codes,
    "/api/plugins/manager": api_skills.handle_plugin_manager_list,
    "/.well-known/agent-card.json": api_a2a.handle_agent_card,
    "/.well-known/agent.json": api_a2a.handle_agent_card,
    "/a2a": api_a2a.handle_a2a_method_not_allowed,
}
for _p, _h in _GET_EXACT.items():
    app.add_api_route(_p, _h, methods=["GET"])


# GPU 运行时按需启用（状态查询 / 手动触发安装）
def _gpu_status():
    from app.gpu_runtime import detect_nvidia, gpu_enabled
    return {"has_nvidia": detect_nvidia() is not None, "enabled": gpu_enabled()}

def _gpu_install():
    from app.gpu_runtime import ensure_gpu_runtime
    return ensure_gpu_runtime(auto=True)

app.add_api_route("/api/gpu/status", _gpu_status, methods=["GET"])
app.add_api_route("/api/gpu/install", _gpu_install, methods=["POST"])


# GET 路径参数路由（精确路由之后注册）
app.add_api_route("/api/skills/{name}", api_skills.handle_skill_detail,
                  methods=["GET"])
app.add_api_route("/api/artifacts/file/{aid}", api_artifacts.handle_file,
                  methods=["GET"])
app.add_api_route("/artifacts/{rest:path}",
                  api_observability.handle_artifacts_static, methods=["GET"])
app.add_api_route("/api/replays/{thread_id}",
                  api_observability.handle_replay_detail, methods=["GET"])
app.add_api_route("/api/rag/documents/{doc_id}",
                  api_chat.handle_rag_document_detail, methods=["GET"])
app.add_api_route("/api/eval/reports/{report_name}",
                  api_eval.handle_eval_report_detail, methods=["GET"])
app.add_api_route("/api/orchestration/history/{record_id}",
                  api_chat.handle_orchestration_history_detail,
                  methods=["GET"])


# ============================================================================
# Durable Execution 新式路由（须在 catch-all 之前）
# ============================================================================

from app.api import durable as api_durable  # noqa: E402
app.add_api_route("/api/durable/plan", api_durable.durable_preview_plan, methods=["POST"])

app.add_api_route("/api/durable/tasks", api_durable.durable_list_tasks,
                  methods=["GET"])
app.add_api_route("/api/durable/tasks", api_durable.durable_create_task,
                  methods=["POST"])
app.add_api_route("/api/durable/recover", api_durable.durable_recover,
                  methods=["POST"])
app.add_api_route("/api/durable/tasks/{tail:path}",
                  api_durable.durable_task_route,
                  methods=["GET", "POST", "DELETE"])

# 文件级快照路由（列出 / 还原）
from app.api import snapshots as api_snapshots  # noqa: E402
app.add_api_route("/api/snapshots", api_snapshots.handle_snapshots_list,
                  methods=["GET"])
app.add_api_route("/api/snapshots/restore", api_snapshots.handle_snapshot_restore,
                  methods=["POST"])


# ============================================================================
# POST 精确路由
# ============================================================================

_POST_EXACT = {
    "/api/clear": api_chat.handle_clear,
    "/api/chat": api_chat.handle_chat,
    "/api/resume": api_chat.handle_resume,
    "/api/rollback": api_chat.handle_rollback,
    "/api/stop": api_chat.handle_stop,
    "/api/groups": api_chat.handle_groups,
    "/api/golden/draft": api_chat.handle_golden_draft,
    "/api/golden/draft-action": api_chat.handle_golden_draft_action,
    "/api/memory/brief": api_memory.handle_memory_brief_post,
    "/api/memory/brief/regen": api_memory.handle_memory_brief_regen,
    "/api/settings": api_models.handle_settings_post,
    "/api/memories": api_memory.handle_memories_post,
    "/api/feedback": api_memory.handle_feedback_post,
    "/api/memory/synthesize": api_memory.handle_synthesize_post,
    "/api/memory/retract": api_memory.handle_memory_retract,
    "/api/memory/reinstate": api_memory.handle_memory_reinstate,
    "/api/memory/link": api_memory.handle_memory_link,
    "/api/memory/rebuild-links": api_memory.handle_memory_rebuild_links,
    "/api/sessions": api_sessions.handle_session_save,
    "/api/models-config": api_models.handle_models_config_post,
    "/api/service-keys": api_models.handle_service_keys_post,
    "/api/models/discover": api_models.handle_models_discover,
    "/api/models/test": api_models.handle_models_test,
    "/api/image-config": api_models.handle_image_config_post,
    "/api/automations": api_models.handle_automations_post,
    "/api/workers": api_models.handle_worker_save,
    "/api/browse": api_files.handle_browse_post,
    "/api/a2a": api_a2a.handle_a2a_directory_post,
    "/a2a": api_a2a.handle_a2a_rpc,
    "/api/skills": api_skills.handle_skill_create,
    "/api/skills/import": api_skills.handle_skill_import,
    "/api/plugins": api_skills.handle_plugin_import,
    "/api/mcp": api_mcp.handle_mcp_add,
    "/api/mcp/toggle": api_mcp.handle_mcp_toggle,
    "/api/program": api_chat.handle_program_post,
    "/api/market/install": api_market.handle_market_install,
    "/api/rag/documents": api_chat.handle_rag_add,
    "/api/rag/upload": api_chat.handle_rag_upload,
    "/api/orchestration/run": api_chat.handle_orchestration_run,
    "/api/eval/run": api_eval.handle_eval_run,
    "/api/eval/datasets": api_eval.handle_eval_dataset_create,
    "/api/plugins/manager/enable": api_skills.handle_plugin_manager_enable,
    "/api/plugins/manager/disable": api_skills.handle_plugin_manager_disable,
    "/api/plugins/manager/uninstall": api_skills.handle_plugin_manager_uninstall,
    "/api/plugins/manager/install": api_skills.handle_plugin_manager_install,
    "/api/plugins/manager/update": api_skills.handle_plugin_manager_update,
    "/api/security/audit/cleanup": api_security.handle_security_audit_cleanup,
    "/api/schema/validate": api_observability.handle_schema_validate,
    "/api/schema/typescript": api_observability.handle_schema_typescript,
    "/api/errors/classify": api_observability.handle_error_classify,
    "/api/client-log": api_observability.handle_client_log,
    "/api/security/api-keys": api_security.handle_security_api_key_create,
}
for _p, _h in _POST_EXACT.items():
    app.add_api_route(_p, _h, methods=["POST"])

app.add_api_route("/api/upload", api_files.handle_upload, methods=["POST"])


# POST 路径参数路由
app.add_api_route("/api/skills/{name}", api_skills.handle_skill_update,
                  methods=["POST"])
app.add_api_route("/api/a2a/inbox/{iid}/read", api_a2a.handle_a2a_inbox_read,
                  methods=["POST"])
app.add_api_route("/api/rag/documents/{doc_id}/reindex",
                  api_chat.handle_rag_reindex, methods=["POST"])
app.add_api_route("/api/rag/documents/{doc_id}/update",
                  api_chat.handle_rag_document_update, methods=["POST"])
app.add_api_route("/api/security/api-keys/{key_id}/rotate",
                  api_security.handle_security_api_key_rotate, methods=["POST"])
app.add_api_route("/api/security/api-keys/{key_id}/update",
                  api_security.handle_security_api_key_update, methods=["POST"])


# ============================================================================
# DELETE 精确路由
# ============================================================================

_DELETE_EXACT = {
    "/api/a2a": api_a2a.handle_a2a_delete,
    "/api/tasks": api_memory.handle_tasks_delete,
    "/api/plugins": api_skills.handle_plugin_delete,
    "/api/mcp": api_mcp.handle_mcp_delete,
    "/api/market": api_market.handle_market_delete,
    "/api/image-config": api_models.handle_image_config_delete,
    "/api/automations": api_models.handle_automations_delete,
    "/api/models-config": api_models.handle_models_config_delete,
    "/api/memories": api_memory.handle_memories_delete,
}
for _p, _h in _DELETE_EXACT.items():
    app.add_api_route(_p, _h, methods=["DELETE"])


# DELETE 路径参数路由
app.add_api_route("/api/skills/{name}", api_skills.handle_skill_delete,
                  methods=["DELETE"])
app.add_api_route("/api/sessions/{name}", api_sessions.handle_session_delete,
                  methods=["DELETE"])
app.add_api_route("/api/sessions/{name}/recover",
                  api_session_recovery.handle_recover_session, methods=["POST"])
app.add_api_route("/api/sessions/{name}/discard",
                  api_session_recovery.handle_discard_session, methods=["POST"])
app.add_api_route("/api/artifacts/{aid}", api_artifacts.handle_delete,
                  methods=["DELETE"])
app.add_api_route("/api/a2a/inbox/{iid}", api_a2a.handle_a2a_inbox_delete,
                  methods=["DELETE"])
app.add_api_route("/api/rag/documents/{doc_id}",
                  api_chat.handle_rag_delete_document, methods=["DELETE"])
app.add_api_route("/api/security/api-keys/{key_id}",
                  api_security.handle_security_api_key_delete,
                  methods=["DELETE"])
app.add_api_route("/api/orchestration/history/{record_id}",
                  api_chat.handle_orchestration_history_delete,
                  methods=["DELETE"])
app.add_api_route("/api/eval/reports/{report_name}",
                  api_eval.handle_eval_report_delete, methods=["DELETE"])
app.add_api_route("/api/eval/datasets/{dataset_name}",
                  api_eval.handle_eval_dataset_delete, methods=["DELETE"])
app.add_api_route("/api/replays/{thread_id}",
                  api_observability.handle_replay_delete, methods=["DELETE"])


# ============================================================================
# 静态文件 + SPA 回退（必须最后注册，catch-all）
# ============================================================================

@app.get("/{path:path}")
async def serve_static(request: Request, path: str):
    # 生成产物位于可写目录（DATA_DIR/generated），不在只读 web 内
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


# ============================================================================
# 启动
# ============================================================================

if __name__ == "__main__":
    import uvicorn
    from app.models_config import (
        configured_default_base_url, configured_default_model)
    from app.scheduler import AutomationScheduler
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


