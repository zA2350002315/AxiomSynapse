# -*- coding: utf-8 -*-
"""对话控制与 Golden 草稿路由（stop / clear / groups / trace / tools / rollback / golden draft）。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path

from fastapi import Depends, Request

from app.infra.http_utils import body_json, fail, get_admin_ctx, get_auth_ctx, ok
from app.agent_engine import DEFAULT_MAX_STEPS as _DEFAULT_MAX_STEPS

logger = logging.getLogger("synapse_agent.api_chat")

def _await_engine(coro):
    """经由 app.api.chat（即 app.api_chat）解析 await_engine，兼容测试 monkeypatch。"""
    import sys
    mod = sys.modules.get("app.api.chat")
    fn = getattr(mod, "await_engine", None) if mod is not None else None
    if fn is None:
        from app.bootstrap import await_engine as fn
    return fn(coro)

async def handle_stop(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/stop —— 终止指定 thread 执行。"""
    body = await body_json(request)
    thread_id = str(body.get("thread_id") or "default")
    task = ctx.running.get(thread_id)
    stopped = bool(task and not task.done())
    if stopped:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return ok({"stopped": stopped, "thread_id": thread_id})

async def handle_clear(request: Request, ctx=Depends(get_auth_ctx)):
    """清空会话上下文；不经过模型，也不依赖默认模型配置。"""
    body = await body_json(request)
    thread_id = str(body.get("thread_id") or "default")
    previous = ctx.running.get(thread_id)
    async def clear():
        if previous and not previous.done():
            previous.cancel()
            await asyncio.gather(previous, return_exceptions=True)
        await _await_engine(ctx.agent.clear_session(thread_id))
        from app.memory.chat_history import clear_thread_messages
        await asyncio.to_thread(clear_thread_messages, thread_id)
        from app.bootstrap import _clear_request_cache
        _clear_request_cache(thread_id)
    task = asyncio.create_task(clear())
    ctx.running[thread_id] = task
    try:
        await task
        return ok({"thread_id": thread_id, "cleared": True})
    except asyncio.CancelledError:
        return fail(499, "清空操作已被取消", "CANCELLED")
    except Exception:
        logger.exception("清空会话失败: %s", thread_id)
        return fail(503, "清空会话失败，请重试", "CLEAR_FAILED")
    finally:
        if ctx.running.get(thread_id) is task:
            ctx.running.pop(thread_id, None)

async def handle_groups(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/groups —— 工具组白名单（即时生效 + 落盘）。"""
    body = await body_json(request)
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    groups = body.get("groups")
    if groups is not None and not isinstance(groups, list):
        return fail(400, "groups 必须是数组", "INVALID_PARAM")
    if groups is not None and not all(isinstance(g, str) and g.strip() for g in groups):
        return fail(400, "groups 元素必须是非空字符串", "INVALID_PARAM")
    active = ctx.agent.set_active_groups(groups)
    from app.services.settings_store import save_runtime_settings
    saved = save_runtime_settings(active_tool_groups=groups, tool_groups_given=True)
    return ok({"active_groups": active or "all",
               "persisted": saved["active_tool_groups"]})

async def handle_trace(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/trace —— 节点级轨迹事件。"""
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    return ok({"events": ctx.agent.tracer.events()})

async def handle_tools(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/tools —— 已注册工具清单。"""
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    agent = ctx.agent
    specs = agent.tool_specs()
    return ok({"tools": specs, "total": len(specs),
               "active_groups": sorted(agent.active_groups)
               if agent.active_groups else "all"})

async def handle_rollback(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/rollback {thread_id, index} —— 回退到指定快照。"""
    body = await body_json(request)
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    thread_id = str(body.get("thread_id") or "default")
    try:
        index = int(body.get("index"))
    except (TypeError, ValueError):
        return fail(400, "index 必须是整数", "INVALID_PARAM")
    running = ctx.running.get(thread_id)
    if running is not None and not running.done():
        return fail(409, "会话仍在执行，请先停止后再回退", "THREAD_BUSY")
    try:
        result = await _await_engine(ctx.agent.rollback_thread(thread_id, index))
        return ok(result)
    except BlockingIOError as exc:
        return fail(409, str(exc), "THREAD_BUSY")
    except Exception as exc:  # noqa: BLE001
        return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")

