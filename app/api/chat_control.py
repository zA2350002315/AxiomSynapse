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

_DRAFTS_PATH = Path("data") / "eval" / "golden_drafts.json"
_DRAFTS_LOCK = threading.RLock()

def _await_engine(coro):
    """经由 app.api.chat（即 app.api_chat）解析 await_engine，兼容测试 monkeypatch。"""
    import sys
    mod = sys.modules.get("app.api.chat")
    fn = getattr(mod, "await_engine", None) if mod is not None else None
    if fn is None:
        from app.bootstrap import await_engine as fn
    return fn(coro)


async def handle_golden_draft(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/golden/draft —— 把一条运行日志起草为评测用例（不并入正式集）。"""
    body = await body_json(request)
    thread_id = str(body.get("thread_id") or "").strip()
    text = str(body.get("text") or "").strip()
    if not text:
        return fail(400, "text 不能为空", "INVALID_PARAM")
    fields = body.get("fields") or {}

    # 查询原文：该线程首条 user 消息（兼容 t 前缀差异）
    query = ""
    if thread_id and not ctx.ensure_agent():
        for tid in (thread_id, "t" + thread_id):
            try:
                st = ctx.agent.sessions.get(tid)
                msgs = (st.messages if st else None) or []
                query = next((m.get("content", "") for m in msgs
                              if m.get("role") == "user"), "")[:400]
                if query:
                    break
            except Exception:  # noqa: BLE001
                continue

    draft = {
        "id": f"log_{int(time.time())}",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "run-log",
        "thread_id": thread_id,
        "trigger": {"tag": fields.get("tag"), "cat": fields.get("cat"),
                    "step": fields.get("step"), "dur_ms": fields.get("dur_ms"),
                    "tool": fields.get("tool"), "ok": fields.get("ok")},
        "log_text": text[:600],
        "query": query or text[:200],
        "max_steps": int(body.get("max_steps") or _DEFAULT_MAX_STEPS),
        "expectation": str(body.get("expectation") or ""),
        "status": "draft",
    }

    def _save_draft():
        with _DRAFTS_LOCK:
            _DRAFTS_PATH.parent.mkdir(parents=True, exist_ok=True)
            data = {"cases": []}
            if _DRAFTS_PATH.exists():
                try:
                    data = json.loads(_DRAFTS_PATH.read_text(encoding="utf-8")) \
                        or {"cases": []}
                except Exception:  # noqa: BLE001
                    data = {"cases": []}
            data.setdefault("cases", []).append(draft)
            _DRAFTS_PATH.write_text(
                json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            return len(data["cases"])
    total_drafts = await asyncio.to_thread(_save_draft)
    logger.info(f"[golden] 起草用例 {draft['id']}（{fields.get('tag') or 'log'}）")
    return ok({"draft": draft, "total_drafts": total_drafts})


async def handle_golden_draft_action(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/golden/draft-action —— {id, action: promote|delete}。"""
    body = await body_json(request)
    did = str(body.get("id") or "")
    action = str(body.get("action") or "")
    if not did or action not in ("promote", "delete"):
        return fail(400, "需要 id 与 action（promote/delete）", "INVALID_PARAM")

    def _apply_action():
        with _DRAFTS_LOCK:
            _DRAFTS_PATH.parent.mkdir(parents=True, exist_ok=True)
            drafts = {"cases": []}
            if _DRAFTS_PATH.exists():
                try:
                    drafts = json.loads(_DRAFTS_PATH.read_text(encoding="utf-8")) \
                        or {"cases": []}
                except Exception:  # noqa: BLE001
                    drafts = {"cases": []}
            cases = drafts.get("cases") or []
            idx = next((i for i, c in enumerate(cases) if c.get("id") == did), -1)
            if idx < 0:
                return False, None, 0
            draft = cases.pop(idx)

            promoted = None
            if action == "promote":
                gs_path = _DRAFTS_PATH.parent / "golden_set.json"
                gs = {"version": 1, "note": "", "cases": []}
                if gs_path.exists():
                    try:
                        gs = json.loads(gs_path.read_text(encoding="utf-8")) or gs
                    except Exception:  # noqa: BLE001
                        gs = {"version": 1, "note": "", "cases": []}
                existing_ids = {c.get("id") for c in gs.get("cases", [])}
                new_id = draft["id"]
                n = 1
                while new_id in existing_ids:
                    n += 1
                    new_id = f"{draft['id']}_{n}"
                promoted = {
                    "id": new_id,
                    "query": draft.get("query") or draft.get("log_text", "")[:200],
                    "max_steps": int(draft.get("max_steps") or _DEFAULT_MAX_STEPS),
                    "source": "run-log",
                    "trigger": draft.get("trigger") or {},
                    "expectation": draft.get("expectation") or "",
                    "origin_log": draft.get("log_text", "")[:300],
                }
                gs.setdefault("cases", []).append(promoted)
                gs_path.write_text(json.dumps(gs, ensure_ascii=False, indent=1),
                                   encoding="utf-8")

            drafts["cases"] = cases
            _DRAFTS_PATH.write_text(
                json.dumps(drafts, ensure_ascii=False, indent=1), encoding="utf-8")
            return True, promoted, len(cases)

    found, promoted, total_drafts = await asyncio.to_thread(_apply_action)
    if not found:
        return fail(404, f"草稿 {did} 不存在", "NOT_FOUND")
    logger.info(f"[golden] 草稿 {did} -> {action}")
    return ok({"action": action, "promoted": promoted,
               "total_drafts": total_drafts})


# ============================================================================
# 停止 / 工具组 / 轨迹 / 工具
# ============================================================================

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

