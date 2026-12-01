# -*- coding: utf-8 -*-
"""运维 / 可观测域 HTTP 路由（原生 FastAPI）：健康 / 上下文 / 回放 / 性能 / Schema / 错误。"""
import json
import logging
import os
import asyncio
import threading
import time

from fastapi import Depends, Request
from fastapi.responses import FileResponse

from app.http_utils import body_json, fail, get_auth_ctx, ok
from app.state_schema import sp
from synapse_agent.keys import LAST_MODEL_KEY

logger = logging.getLogger("synapse_agent.api_observability")
_CLIENT_LOG_FILE_LOCK = threading.Lock()


async def handle_health(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/health —— 存活 / 就绪探测（不触发引擎初始化）。"""
    agent = ctx.agent
    engine = "ready" if (agent is not None
                         and getattr(agent, "app", None) is not None) else "lazy"
    try:
        from app.models_config import configured_default_model
        has_model = bool(configured_default_model())
    except Exception:  # noqa: BLE001
        has_model = False
    from app.integration import get_integration_state
    int_state = get_integration_state()
    try:
        from app.plugins import get_plugin_manager
        plugin_count = len(get_plugin_manager().discover())
    except Exception:  # noqa: BLE001
        plugin_count = 0
    try:
        from app.ws_manager import ws_manager
        ws_connections = ws_manager.connection_count
    except Exception:  # noqa: BLE001
        ws_connections = 0
    try:
        active_sessions = len(getattr(agent, "sessions", {})) if agent else 0
    except Exception:  # noqa: BLE001
        active_sessions = 0
    return ok({
        "engine": engine,
        "has_default_model": has_model,
        "port": ctx.port,
        "ts": time.time(),
        "pid": os.getpid(),
        "runtime": {"ws_connections": ws_connections,
                    "active_sessions": active_sessions},
        "integrations": {
            "replay_manager": getattr(ctx.svc, "replay_manager", None) is not None,
            "rag_pipeline": int_state.get("rag_pipeline") is not None,
            "plugin_manager": plugin_count,
            "orchestration": True,
            "observability": True,
        },
    })


async def handle_context_stats(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/context/stats?thread_id=xxx —— 上下文 token 用量 + 压缩历史。"""
    from app.session_io import estimate_tokens, effective_context_budget
    agent = ctx.agent
    thread_id = request.query_params.get("thread_id", "")
    state = agent.sessions.get(thread_id) if agent and hasattr(agent, "sessions") else None
    model_id = request.query_params.get("model") or (sp.get(state, LAST_MODEL_KEY) if state else None)
    budget = effective_context_budget(agent, model_id) if agent else 60000
    if not thread_id:
        sessions = getattr(agent, "sessions", {}) if agent else {}
        overview = []
        for tid, state in list(sessions.items())[:20]:
            msgs = getattr(state, "messages", []) or []
            tokens = estimate_tokens(json.dumps(msgs, ensure_ascii=False)) if msgs else 0
            overview.append({
                "thread_id": tid[:16] + "..." if len(tid) > 16 else tid,
                "messages": len(msgs), "tokens": tokens,
                "compress_count": sp.get(state, "_compress_count", 0),
            })
        return ok({"budget": budget, "active_sessions": len(sessions),
                   "sessions": overview})

    if state is None:
        return ok({
            "thread_id": thread_id, "budget": budget, "current_tokens": 0,
            "usage_pct": 0, "message_count": 0, "compress_count": 0,
            "last_compress": None, "compress_history": [], "session_loaded": False,
        })
    msgs = getattr(state, "messages", []) or []
    current_tokens = estimate_tokens(json.dumps(msgs, ensure_ascii=False)) if msgs else 0
    scratch = getattr(state, "scratchpad", {}) or {}
    return ok({
        "thread_id": thread_id, "budget": budget,
        "current_tokens": current_tokens,
        "usage_pct": round(current_tokens / budget * 100, 1) if budget else 0,
        "message_count": len(msgs),
        "compress_count": scratch.get("_compress_count", 0),
        "last_compress": scratch.get("_last_compress"),
        "compress_history": scratch.get("_compress_history", []),
        "near_budget": current_tokens >= budget * 0.8,
    })


async def handle_tool_locks(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/tool-locks —— 工具锁状态 + 历史度量。"""
    from app.graph_runtime import _tool_lock_metrics
    agent = ctx.agent
    current_locks = {}
    if agent and hasattr(agent, "_tool_stop_locks"):
        for tid, tool in agent._tool_stop_locks.items():
            current_locks[tid[:16] + "..." if len(tid) > 16 else tid] = tool
    total_triggered = sum(m.get("failure", 0) + m.get("repeat", 0) + m.get("semantic", 0)
                          for m in _tool_lock_metrics.values())
    total_cleared = sum(m.get("cleared", 0) for m in _tool_lock_metrics.values())
    return ok({
        "current_locks": current_locks,
        "locked_count": len(current_locks),
        "metrics": _tool_lock_metrics,
        "total_triggered": total_triggered,
        "total_cleared": total_cleared,
        "active_locks": total_triggered - total_cleared,
    })


def _get_replay_manager():
    """获取回放管理器（优先集成状态，否则按需初始化）。"""
    from app.integration import get_integration_state
    mgr = get_integration_state().get("replay_manager")
    if mgr is not None:
        return mgr
    try:
        from app.session_replay import get_replay_manager
        mgr = get_replay_manager(storage_dir=os.environ.get("SA_REPLAY_DIR", "./data/replays"))
        get_integration_state()["replay_manager"] = mgr
        return mgr
    except Exception:  # noqa: BLE001
        return None


async def handle_replays(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/replays —— 回放记录列表（分页、搜索）。"""
    replay_mgr = _get_replay_manager()
    if replay_mgr is None:
        return fail(503, "会话回放未启用", "SERVICE_UNAVAILABLE")
    try:
        page = max(1, int(request.query_params.get("page", "1")))
        page_size = min(500, max(1, int(request.query_params.get("page_size", "50"))))
        search = request.query_params.get("q", "").lower()
        all_sessions = []
        for sid in replay_mgr.list_sessions():
            s = replay_mgr.get_session(sid)
            if s is not None:
                all_sessions.append(s.to_dict() if hasattr(s, "to_dict") else str(s))
        if search:
            all_sessions = [s for s in all_sessions if search in str(s).lower()]
        total = len(all_sessions)
        start = (page - 1) * page_size
        return ok({
            "sessions": all_sessions[start:start + page_size],
            "count": len(all_sessions[start:start + page_size]),
            "total": total, "page": page, "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_replay_detail(request: Request, thread_id: str,
                               ctx=Depends(get_auth_ctx)):
    """GET /api/replays/{thread_id} —— 单个会话回放详情。"""
    replay_mgr = _get_replay_manager()
    if replay_mgr is None:
        return fail(503, "会话回放未启用", "SERVICE_UNAVAILABLE")
    try:
        session = replay_mgr.get_session(thread_id)
        if session is None:
            return fail(404, "会话不存在", "NOT_FOUND")
        return ok(session.to_dict() if hasattr(session, "to_dict") else session)
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_replay_delete(request: Request, thread_id: str,
                               ctx=Depends(get_auth_ctx)):
    """DELETE /api/replays/{thread_id} —— 删除回放记录。"""
    replay_mgr = _get_replay_manager()
    if replay_mgr is None:
        return fail(503, "会话回放未启用", "SERVICE_UNAVAILABLE")
    try:
        if not replay_mgr.delete_session(thread_id):
            return fail(404, "会话不存在", "NOT_FOUND")
        return ok({"thread_id": thread_id, "deleted": True})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_performance_status(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/performance —— 性能组件状态。"""
    try:
        from app.performance import get_cache_stats, get_pool_stats
        return ok({"cache": get_cache_stats(), "pool": get_pool_stats()})
    except Exception as exc:  # noqa: BLE001
        return ok({"cache": {}, "pool": {}, "note": str(exc)})


async def handle_schema_validate(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/schema/validate —— 校验 JSON 是否符合 Schema。"""
    body = await body_json(request)
    data, schema = body.get("data", ""), body.get("schema", {})
    if not data:
        return fail(400, "缺少 data 字段", "INVALID_PARAM")
    if not schema:
        return fail(400, "缺少 schema 字段", "INVALID_PARAM")
    try:
        from app.schema.validator import validate_json
        result = validate_json(data if isinstance(data, str) else str(data), schema)
        errors = []
        if hasattr(result, "errors") and result.errors:
            for e in result.errors:
                errors.append({"field": e.field, "message": e.message}
                              if hasattr(e, "field") else
                              (e if isinstance(e, dict) else str(e)))
        warnings = []
        if hasattr(result, "warnings") and result.warnings:
            for w in result.warnings:
                warnings.append({"field": w.field, "message": w.message}
                                if hasattr(w, "field") else
                                (w if isinstance(w, dict) else str(w)))
        return ok({"valid": getattr(result, "valid", True),
                   "errors": errors, "warnings": warnings})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_schema_typescript(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/schema/typescript —— 从 JSON Schema 生成 TypeScript 类型。"""
    body = await body_json(request)
    schemas = body.get("schemas", {})
    if not schemas:
        return fail(400, "缺少 schemas 字段", "INVALID_PARAM")
    try:
        from app.schema.type_generator import generate_types_from_schemas
        types = generate_types_from_schemas(schemas)
        return ok({"types": types, "count": len(schemas)})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_error_categories(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/errors/categories —— 错误分类体系。"""
    try:
        from app.errors import ErrorCategory
        cats = [{"name": c.name, "value": c.value,
                 "retryable": c.name in ("TRANSIENT",)} for c in ErrorCategory]
        return ok({"categories": cats, "count": len(cats)})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_error_codes(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/errors/codes —— 错误代码列表。"""
    try:
        from app.errors import ErrorCode
        codes = [{"name": c.name, "value": c.value} for c in ErrorCode]
        return ok({"codes": codes, "count": len(codes)})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_error_classify(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/errors/classify —— 分类一个异常。"""
    body = await body_json(request)
    etype, emsg = body.get("error_type", ""), body.get("error_message", "")
    if not etype:
        return fail(400, "缺少 error_type 字段", "INVALID_PARAM")
    try:
        from app.errors import classify_error, is_retryable
        try:
            exc = type(etype, (Exception,), {})(emsg)
        except Exception:  # noqa: BLE001
            exc = Exception(emsg)
        cat = classify_error(exc)
        return ok({
            "error_type": etype,
            "category": cat.value if hasattr(cat, "value") else str(cat),
            "retryable": is_retryable(exc),
        })
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


# ============================================================================
# 前端客户端错误回传
# ============================================================================

# 单进程内对相同指纹的客户端错误做去重，避免错误风暴刷屏 / 自我递归
_CLIENT_LOG_SEEN: dict = {}
_CLIENT_LOG_MAX_BYTES = 5 * 1024 * 1024  # client.log 超过 5MB 则截断重写


async def handle_client_log(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/client-log —— 前端未捕获错误 / Promise rejection 回传（JSONL 落盘）。

    只做留痕，不影响任何业务链路；对相同消息去重、对文件大小封顶。
    """
    body = await body_json(request, {})
    message = str(body.get("message", "")).strip()
    if not message:
        return ok({"logged": False})
    level = str(body.get("level", "error"))[:16]
    fp = f"{level}:{message[:160]}"
    now = time.time()
    last = _CLIENT_LOG_SEEN.get(fp)
    if last is not None and now - last < 30:
        return ok({"logged": False, "dedup": True})
    _CLIENT_LOG_SEEN[fp] = now
    if len(_CLIENT_LOG_SEEN) > 500:  # 字典封顶，避免长跑膨胀
        for k in list(_CLIENT_LOG_SEEN)[:100]:
            _CLIENT_LOG_SEEN.pop(k, None)

    record = {
        "ts": now,
        "level": level,
        "message": message[:1000],
        "stack": str(body.get("stack", ""))[:2000],
        "url": str(body.get("url", ""))[:300],
        "line": body.get("line"),
        "col": body.get("col"),
        "user_agent": request.headers.get("user-agent", "")[:200],
    }
    try:
        def _append_client_log():
            from app.storage import PROJECT_ROOT
            log_path = PROJECT_ROOT / "data" / "logs" / "client.log"
            with _CLIENT_LOG_FILE_LOCK:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                # 超过上限则截断（保留尾部较新的记录）
                if log_path.exists() and log_path.stat().st_size > _CLIENT_LOG_MAX_BYTES:
                    tail = log_path.read_bytes()[-_CLIENT_LOG_MAX_BYTES // 2:]
                    log_path.write_bytes(tail)
                with log_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
        await asyncio.to_thread(_append_client_log)
    except Exception as exc:  # noqa: BLE001 - 留痕失败不向前端报错
        logger.warning("write client.log failed: %s", exc)
        return ok({"logged": False})
    return ok({"logged": True})


# ============================================================================
# 运行时日志环 / 健康聚合统计 / 产物静态服务
# ============================================================================

async def handle_runtime_logs(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/logs —— 运行时引擎日志环形缓冲（最近 2000 条）。"""
    from app.log_ring import _LOG_RING, _RING_LOCK
    from app.http_utils import qfirst
    level = qfirst(request, "level").lower()
    keyword = qfirst(request, "q").lower()
    try:
        limit = min(int(qfirst(request, "limit", "500")), 2000)
    except ValueError:
        limit = 500
    try:
        since = int(qfirst(request, "since", "0"))
    except ValueError:
        since = 0

    with _RING_LOCK:
        entries = list(_LOG_RING)

    filtered = []
    for ts, text, lvl, seq, fields in entries:
        if seq <= since:
            continue
        if level and lvl != level:
            continue
        if keyword and keyword not in text.lower():
            continue
        filtered.append({"ts": ts, "text": text, "level": lvl,
                         "seq": seq, "f": fields})
    if len(filtered) > limit:
        filtered = filtered[-limit:]
    max_seq = entries[-1][3] if entries else 0
    return ok({"logs": filtered, "total": len(entries), "max_seq": max_seq})


async def handle_health_stats(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/health —— 运行健康聚合统计（日志环 + 系统状态计算）。"""
    from collections import Counter
    from app.log_ring import _LOG_RING, _RING_LOCK, _SERVER_START_TIME
    with _RING_LOCK:
        entries = list(_LOG_RING)
    now = time.time()
    recent = [e for e in entries if now - e[0] < 3600]
    if not recent:
        recent = entries[-200:] if entries else []

    level_counts = Counter(e[2] for e in recent)

    recent_errors = []
    for ts, text, lvl, seq, fields in reversed(recent):
        if lvl in ("error", "warn"):
            recent_errors.append({"ts": ts, "text": text[:200], "level": lvl})
            if len(recent_errors) >= 5:
                break

    import re as _re
    slow_re = _re.compile(r"\[slow\]\s+(\S+)\s+(\d+)ms")
    slow_reqs = []
    for ts, text, lvl, seq, fields in reversed(recent):
        m = slow_re.search(text)
        if m:
            slow_reqs.append({"ts": ts, "path": m.group(1),
                              "ms": int(m.group(2))})
            if len(slow_reqs) >= 5:
                break

    tool_calls = tool_fails = 0
    tool_durs = []
    for ts, text, lvl, seq, fields in recent:
        if fields and fields.get("tag") == "tool":
            tool_calls += 1
            if fields.get("ok") is False:
                tool_fails += 1
            if fields.get("dur_ms"):
                tool_durs.append(fields["dur_ms"])

    llm_calls = total_tokens = cache_hits = 0
    for ts, text, lvl, seq, fields in recent:
        if fields and fields.get("tag") == "llm":
            llm_calls += 1
            if fields.get("total_tokens"):
                total_tokens += fields["total_tokens"]
            if fields.get("hit_tokens"):
                cache_hits += fields["hit_tokens"]

    current_model = "default"
    try:
        from app.models_config import load_models
        current_model = load_models().get("default_model", "default")
    except Exception:  # noqa: BLE001
        pass

    return ok({
        "status": "ok",
        "uptime_sec": int(now - _SERVER_START_TIME) if _SERVER_START_TIME else None,
        "current_model": current_model,
        "log_counts": {
            "error": level_counts.get("error", 0),
            "warn": level_counts.get("warn", 0),
            "ok": level_counts.get("ok", 0),
            "info": level_counts.get("info", 0),
            "total": len(recent),
        },
        "recent_errors": recent_errors,
        "slow_requests": slow_reqs,
        "tool_stats": {
            "calls": tool_calls,
            "failures": tool_fails,
            "failure_rate": round(tool_fails / tool_calls * 100, 1) if tool_calls else 0,
            "avg_dur_ms": round(sum(tool_durs) / len(tool_durs)) if tool_durs else 0,
        },
        "llm_stats": {
            "calls": llm_calls,
            "total_tokens": total_tokens,
            "cache_hit_rate": round(cache_hits / total_tokens * 100, 1) if total_tokens else 0,
        },
    })


async def handle_artifacts_static(request: Request, rest: str,
                                  ctx=Depends(get_auth_ctx)):
    """GET /artifacts/{rest} —— 静态服务统一产物目录（带目录穿越防护）。"""
    from app.artifacts import ARTIFACTS_ROOT
    from app.bootstrap import _static_ctype
    cand = (ARTIFACTS_ROOT / rest.lstrip("/")).resolve()
    root = ARTIFACTS_ROOT.resolve()
    if cand != root and root not in cand.parents:
        return fail(403, "forbidden", "FORBIDDEN")
    if not cand.is_file():
        return fail(404, "not found", "NOT_FOUND")
    return FileResponse(cand, media_type=_static_ctype(cand),
                        headers={"Cache-Control": "no-store, no-cache, must-revalidate"})
