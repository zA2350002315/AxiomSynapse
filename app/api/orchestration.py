# -*- coding: utf-8 -*-
"""多智能体编排 HTTP 路由。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
from pathlib import Path

from fastapi import Depends, Request

from app.http_utils import body_json, fail, get_admin_ctx, get_auth_ctx, ok

logger = logging.getLogger("synapse_agent.api_chat")

def _await_engine(coro):
    """经由 app.api.chat（即 app.api_chat）解析 await_engine，兼容测试 monkeypatch。"""
    import sys
    mod = sys.modules.get("app.api.chat")
    fn = getattr(mod, "await_engine", None) if mod is not None else None
    if fn is None:
        from app.bootstrap import await_engine as fn
    return fn(coro)


async def handle_orchestration_agents(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/orchestration/agents —— 预定义角色列表。"""
    try:
        from app.orchestration import PREDEFINED_ROLES
        agents = [{"name": k,
                   "description": getattr(v, "description", "")
                   or v.system_prompt[:100]}
                  for k, v in PREDEFINED_ROLES.items()]
        return ok({"agents": agents, "count": len(agents)})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


async def handle_orchestration_modes(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/orchestration/modes —— 编排模式列表。"""
    return ok({"modes": ["sequential", "parallel", "debate", "vote",
                         "hierarchical"]})


async def handle_orchestration_run(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/orchestration/run —— 运行多智能体编排。"""
    body = await body_json(request)
    task = body.get("task", "")
    if not task:
        return fail(400, "缺少 task 字段", "INVALID_PARAM")
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    mode = body.get("mode", "sequential")
    roles = body.get("roles") or ["researcher", "coder", "critic"]
    try:
        from app.orchestration import create_role_agent, create_orchestrator
        from app.orchestration.history import get_orchestration_history
        agents = [create_role_agent(r, agent=ctx.agent, clone_agent=True)
                  for r in roles]
        orchestrator = create_orchestrator(mode, agents)
        started = time.time()
        result = await _await_engine(orchestrator.run(task, thread_id="orch_" + __import__("uuid").uuid4().hex))
        steps = [{"agent": name, **output} for name, output in result.agent_results.items()]
        rid = get_orchestration_history().save(
            task=task, mode=mode, roles=roles,
            final_answer=result.final_answer, errors=result.errors,
            step_count=len(steps), steps=steps, status="completed",
            duration_ms=(time.time() - started) * 1000)
        return ok({
            "id": rid, "mode": mode, "roles": roles,
            "final_answer": result.final_answer, "errors": result.errors,
            "step_count": len(steps),
            "duration_ms": (time.time() - started) * 1000})
    except Exception as exc:  # noqa: BLE001
        try:
            from app.orchestration.history import get_orchestration_history
            get_orchestration_history().save(
                task=task, mode=mode, roles=roles, status="failed",
                error_message=f"{type(exc).__name__}: {exc}")
        except Exception:  # noqa: BLE001
            pass
        return fail(500, f"{type(exc).__name__}: {exc}", "ORCHESTRATION_ERROR")


async def handle_orchestration_history_list(request: Request,
                                            ctx=Depends(get_auth_ctx)):
    """GET /api/orchestration/history —— 编排历史（分页、过滤、搜索）。"""
    try:
        from app.orchestration.history import get_orchestration_history
        page = max(1, int(request.query_params.get("page", "1")))
        page_size = min(100, max(1, int(request.query_params.get("page_size", "20"))))
        records, total = get_orchestration_history().list(
            mode=(request.query_params.get("mode") or None),
            page=page, page_size=page_size,
            q=request.query_params.get("q", ""))
        return ok({"items": records, "total": total, "page": page,
                   "page_size": page_size,
                   "total_pages": (total + page_size - 1) // page_size})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "ORCHESTRATION_ERROR")


async def handle_orchestration_history_detail(request: Request, record_id: str,
                                              ctx=Depends(get_auth_ctx)):
    """GET /api/orchestration/history/{id} —— 编排历史详情。"""
    try:
        from app.orchestration.history import get_orchestration_history
        record = get_orchestration_history().get(record_id)
        if record is None:
            return fail(404, f"记录不存在: {record_id}", "NOT_FOUND")
        return ok(record)
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "ORCHESTRATION_ERROR")


async def handle_orchestration_history_delete(request: Request, record_id: str,
                                              ctx=Depends(get_auth_ctx)):
    """DELETE /api/orchestration/history/{id} —— 删除编排历史。"""
    try:
        from app.orchestration.history import get_orchestration_history
        if not get_orchestration_history().delete(record_id):
            return fail(404, f"记录不存在: {record_id}", "NOT_FOUND")
        return ok({"id": record_id, "deleted": True})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "ORCHESTRATION_ERROR")
