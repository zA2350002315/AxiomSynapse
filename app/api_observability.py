"""运维 / 可观测域 HTTP 路由处理器（从 api_system.py 按业务域拆分而来）：健康 / 上下文 / 回放 / 性能 / Schema / 错误。"""
import logging
import time
from urllib.parse import urlparse, parse_qs

from app.state_schema import sp

logger = logging.getLogger("synapse_agent.api_observability")


def handle_health(h):
    """GET /api/health —— 存活 / 就绪探测（scripts/serve.py、容器探针、负载均衡用）。

    与 /api/models 的区别：本端点**不触发引擎初始化**、不返回模型清单（不把配置
    详情暴露给探测方），只回答"进程活着吗 / 引擎图物化了吗 / 默认模型配了吗"。

    引擎是懒启动的（首次 /api/chat 才物化），故 ``engine="lazy"`` 是正常状态、
    不代表服务异常——就绪以能否响应本请求为准（``ok=true``）。
    """
    agent = getattr(h.svc, "AGENT", None)
    # AGENT 是 _Services 建实例时的快照引用，懒启动完成前为 None
    engine = ("ready" if (agent is not None
                          and getattr(agent, "app", None) is not None) else "lazy")
    try:
        from app.models_config import configured_default_model
        has_model = bool(configured_default_model())
    except Exception:  # noqa: BLE001 - 配置读不到不影响存活判定
        has_model = False
    # 集成模块状态
    from app.integration import get_integration_state
    _int_state = get_integration_state()
    try:
        from app.plugins import get_plugin_manager
        _pm = get_plugin_manager()
        _plugin_count = len(_pm.discover()) if _pm.plugins_dir else 0
    except Exception:
        _plugin_count = 0
    # 运行时状态
    try:
        from app.ws_manager import ws_manager
        ws_connections = ws_manager.connection_count
    except Exception:
        ws_connections = 0
    try:
        active_sessions = len(getattr(agent, "sessions", {})) if agent else 0
    except Exception:
        active_sessions = 0
    import os as _os
    h._success({
        "ok": True,
        "engine": engine,
        "has_default_model": has_model,
        "port": getattr(h.svc, "PORT", None),
        "ts": time.time(),
        "pid": _os.getpid(),
        "runtime": {
            "ws_connections": ws_connections,
            "active_sessions": active_sessions,
        },
        "integrations": {
            "replay_manager": getattr(h.svc, "replay_manager", None) is not None,
            "rag_pipeline": _int_state.get("rag_pipeline") is not None,
            "plugin_manager": _plugin_count,
            "orchestration": True,
            "observability": True,
        },
    })




def handle_context_stats(h):
    """GET /api/context/stats?thread_id=xxx —— 当前会话上下文 token 用量 + 压缩历史。

    返回：预算、当前估算 token、消息数、压缩次数、每次压缩的前后 token/压缩条数。
    无 thread_id 时返回全局预算和所有活跃会话的概览。
    """
    from app.session_io import estimate_tokens
    import json as _json
    agent = getattr(h.svc, "AGENT", None)
    budget = getattr(agent, "max_context_tokens", 60000) if agent else 60000

    _qs = parse_qs(urlparse(h.path).query)
    thread_id = _qs.get("thread_id", [""])[0]
    if not thread_id:
        # 无指定会话：返回全局概览
        sessions = getattr(agent, "sessions", {}) if agent else {}
        overview = []
        for tid, state in list(sessions.items())[:20]:
            msgs = getattr(state, "messages", []) or []
            tokens = estimate_tokens(_json.dumps(msgs, ensure_ascii=False)) if msgs else 0
            overview.append({
                "thread_id": tid[:16] + "..." if len(tid) > 16 else tid,
                "messages": len(msgs),
                "tokens": tokens,
                "compress_count": sp.get(state, "_compress_count", 0) if hasattr(state, "scratchpad") else 0,
            })
        h._success({
            "budget": budget,
            "active_sessions": len(sessions),
            "sessions": overview,
        })
        return

    # 指定会话：返回详细状态
    state = None
    if agent and hasattr(agent, "sessions"):
        state = agent.sessions.get(thread_id)
    if state is None:
        h._success({
            "thread_id": thread_id,
            "budget": budget,
            "current_tokens": 0,
            "usage_pct": 0,
            "message_count": 0,
            "compress_count": 0,
            "last_compress": None,
            "compress_history": [],
            "session_loaded": False,
        })
        return

    msgs = getattr(state, "messages", []) or []
    current_tokens = estimate_tokens(_json.dumps(msgs, ensure_ascii=False)) if msgs else 0
    scratch = getattr(state, "scratchpad", {}) or {}
    h._success({
        "thread_id": thread_id,
        "budget": budget,
        "current_tokens": current_tokens,
        "usage_pct": round(current_tokens / budget * 100, 1) if budget else 0,
        "message_count": len(msgs),
        "compress_count": scratch.get("_compress_count", 0),
        "last_compress": scratch.get("_last_compress"),
        "compress_history": scratch.get("_compress_history", []),
        "near_budget": current_tokens >= budget * 0.8,
    })


def handle_tool_locks(h):
    """GET /api/tool-locks —— 当前工具锁状态 + 历史度量。

    返回：当前被锁的工具（per-thread）、锁触发历史计数（failure/repeat/semantic/cleared）。
    用于诊断"工具被锁定"问题，前端诊断面板可展示。
    """
    from app.agent_engine.guard_mixin import _tool_lock_metrics
    agent = getattr(h.svc, "AGENT", None)
    current_locks = {}
    if agent and hasattr(agent, "_tool_stop_locks"):
        for tid, tool in agent._tool_stop_locks.items():
            current_locks[tid[:16] + "..." if len(tid) > 16 else tid] = tool
    # 汇总 metrics
    total_triggered = sum(m.get("failure", 0) + m.get("repeat", 0) + m.get("semantic", 0)
                          for m in _tool_lock_metrics.values())
    total_cleared = sum(m.get("cleared", 0) for m in _tool_lock_metrics.values())
    h._success({
        "current_locks": current_locks,
        "locked_count": len(current_locks),
        "metrics": _tool_lock_metrics,
        "total_triggered": total_triggered,
        "total_cleared": total_cleared,
        "active_locks": total_triggered - total_cleared,
    })

# ============================================================================
# 可观测性 - 会话回放接口
# ============================================================================

def _get_replay_manager():
    """获取回放管理器：优先集成状态，都没有则按需初始化（不依赖首次聊天触发 ensure_agent）。"""
    from app.integration import get_integration_state
    mgr = get_integration_state().get("replay_manager")
    if mgr is not None:
        return mgr
    try:
        from app.session_replay import get_replay_manager
        import os
        mgr = get_replay_manager(storage_dir=os.environ.get("SA_REPLAY_DIR", "./data/replays"))
        get_integration_state()["replay_manager"] = mgr
        return mgr
    except Exception:
        return None


def handle_replays(h):
    """GET /api/replays —— 列出会话回放记录（支持分页和搜索）。

    参数：
    - page: 页码（默认 1）
    - page_size: 每页数量（默认 50）
    - q: 搜索关键词（可选）
    - limit: 兼容旧参数（默认 50）
    """
    replay_mgr = _get_replay_manager()
    if replay_mgr is None:
        h._error(503, "会话回放未启用", "SERVICE_UNAVAILABLE")
        return
    try:
        q = parse_qs(urlparse(h.path).query)
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(500, max(1, int((q.get("page_size") or ["50"])[0])))
        search = (q.get("q") or [""])[0].lower()
        session_ids = replay_mgr.list_sessions()
        # 搜索过滤（先获取所有会话的基本信息）
        all_sessions = []
        for sid in session_ids:
            s = replay_mgr.get_session(sid)
            if s is not None:
                all_sessions.append(s.to_dict() if hasattr(s, "to_dict") else str(s))
        if search:
            all_sessions = [s for s in all_sessions if search in str(s).lower()]
        total = len(all_sessions)
        # 分页
        start = (page - 1) * page_size
        end = start + page_size
        page_sessions = all_sessions[start:end]
        h._success({
            "sessions": page_sessions,
            "count": len(page_sessions),
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_replay_detail(h, rest=""):
    """GET /api/replays/{thread_id} —— 获取单个会话回放详情。
    rest: FastAPI 前缀路由传入的路径后缀（legacy server 不传，兼容默认空）。"""
    replay_mgr = _get_replay_manager()
    if replay_mgr is None:
        h._error(503, "会话回放未启用", "SERVICE_UNAVAILABLE")
        return
    thread_id = rest or h.path.rsplit("/", 1)[-1]
    try:
        session = replay_mgr.get_session(thread_id)
        if session is None:
            h._error(404, "会话不存在", "NOT_FOUND")
            return
        h._success(session.to_dict() if hasattr(session, "to_dict") else session)
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_replay_delete(h, rest=""):
    """DELETE /api/replays/{thread_id} —— 删除会话回放记录。"""
    replay_mgr = _get_replay_manager()
    if replay_mgr is None:
        h._error(503, "会话回放未启用", "SERVICE_UNAVAILABLE")
        return
    thread_id = rest or h.path.rsplit("/", 1)[-1]
    try:
        success = replay_mgr.delete_session(thread_id)
        if not success:
            h._error(404, "会话不存在", "NOT_FOUND")
            return
        h._success({"thread_id": thread_id, "deleted": True})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_replay_prefix_delete(h, remaining: str):
    """DELETE /api/replays/{thread_id} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少会话 ID", "INVALID_PARAM")
        return
    # 直接调用 delete，让它从 h.path 提取 ID
    handle_replay_delete(h)

# ============================================================================
# 性能监控接口
# ============================================================================

def handle_performance_status(h):
    """GET /api/performance —— 性能组件状态（缓存/连接池）。"""
    try:
        from app.performance import get_cache_stats, get_pool_stats
        h._success({
            "cache": get_cache_stats(),
            "pool": get_pool_stats(),
        })
    except Exception as exc:  # noqa: BLE001
        h._success({"cache": {}, "pool": {}, "note": str(exc)})

# ============================================================================
# 类型安全 / Schema 接口
# ============================================================================

def handle_schema_validate(h, body):
    """POST /api/schema/validate —— 校验 JSON 数据是否符合 Schema。"""
    data = body.get("data", "")
    schema = body.get("schema", {})
    if not data:
        h._error(400, "缺少 data 字段", "INVALID_PARAM")
        return
    if not schema:
        h._error(400, "缺少 schema 字段", "INVALID_PARAM")
        return
    try:
        from app.schema.validator import validate_json
        result = validate_json(data if isinstance(data, str) else str(data), schema)
        # 将 ValidationError 对象转换为可序列化的字典
        errors = []
        if hasattr(result, "errors") and result.errors:
            for e in result.errors:
                if hasattr(e, "field") and hasattr(e, "message"):
                    errors.append({"field": e.field, "message": e.message})
                elif isinstance(e, dict):
                    errors.append(e)
                else:
                    errors.append(str(e))
        warnings = []
        if hasattr(result, "warnings") and result.warnings:
            for w in result.warnings:
                if hasattr(w, "field") and hasattr(w, "message"):
                    warnings.append({"field": w.field, "message": w.message})
                elif isinstance(w, dict):
                    warnings.append(w)
                else:
                    warnings.append(str(w))
        h._success({
            "valid": result.valid if hasattr(result, "valid") else True,
            "errors": errors,
            "warnings": warnings,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_schema_typescript(h, body):
    """POST /api/schema/typescript —— 从 JSON Schema 生成 TypeScript 类型定义。"""
    schemas = body.get("schemas", {})
    if not schemas:
        h._error(400, "缺少 schemas 字段", "INVALID_PARAM")
        return
    try:
        from app.schema.type_generator import generate_types_from_schemas
        types = generate_types_from_schemas(schemas)
        h._success({"types": types, "count": len(schemas)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


# ============================================================================
# 错误处理接口
# ============================================================================

def handle_error_categories(h):
    """GET /api/errors/categories —— 列出错误分类体系。"""
    try:
        from app.errors import ErrorCategory
        categories = [{"name": c.name, "value": c.value, "retryable": c.name in ("TRANSIENT",)} for c in ErrorCategory]
        h._success({"categories": categories, "count": len(categories)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_error_codes(h):
    """GET /api/errors/codes —— 列出错误代码列表。"""
    try:
        from app.errors import ErrorCode
        codes = [{"name": c.name, "value": c.value} for c in ErrorCode]
        h._success({"codes": codes, "count": len(codes)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_error_classify(h, body):
    """POST /api/errors/classify —— 分类一个异常错误。"""
    error_type = body.get("error_type", "")
    error_message = body.get("error_message", "")
    if not error_type:
        h._error(400, "缺少 error_type 字段", "INVALID_PARAM")
        return
    try:
        from app.errors import classify_error, is_retryable
        # 构造一个模拟异常来分类
        try:
            exc = type(error_type, (Exception,), {})(error_message)
        except Exception:
            exc = Exception(error_message)
        category = classify_error(exc)
        retryable = is_retryable(exc)
        h._success({
            "error_type": error_type,
            "category": category.value if hasattr(category, "value") else str(category),
            "retryable": retryable,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
