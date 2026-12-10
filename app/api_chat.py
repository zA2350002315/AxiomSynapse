# -*- coding: utf-8 -*-
"""对话 / 执行 / 程序 / RAG / 编排 HTTP 路由（原生 FastAPI）。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import threading
import time
import traceback
from pathlib import Path

from fastapi import Depends, Request
from fastapi.responses import FileResponse, StreamingResponse

from app.http_utils import (body_json, fail, get_auth_ctx, get_admin_ctx, ok, sse_frame)
from app.agent_engine import DEFAULT_MAX_STEPS as _DEFAULT_MAX_STEPS
from app.bootstrap import await_engine

logger = logging.getLogger("synapse_agent.api_chat")

_API_RUN_TIMEOUT = float(os.environ.get("SA_API_RUN_TIMEOUT", "0")) or None
_HEARTBEAT_S = 10.0
_DRAFTS_PATH = Path("data") / "eval" / "golden_drafts.json"
_DRAFTS_LOCK = threading.RLock()




# ============================================================================
# 主对话端点 /api/chat
# ============================================================================

async def handle_chat(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/chat —— SSE 流式（Accept: text/event-stream）或普通 JSON。"""
    body = await body_json(request)
    messages = body.get("messages") or []
    thread_id = str(body.get("thread_id") or "default")
    model = body.get("model")
    mode = str(body.get("mode") or "code")
    request_id = body.get("message_id") or body.get("request_id") \
        or _messages_hash(messages)

    # 取最后一条用户消息
    user_msg = ""
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "user":
            from app.http_utils import flatten_msg
            user_msg = flatten_msg(m)
            break
    if not user_msg:
        return fail(400, "缺少用户消息", "INVALID_PARAM")

    if user_msg == "__clear__":
        return await handle_clear(request, ctx)

    if not model:
        from app.models_config import configured_default_model
        model = configured_default_model()
        if not model:
            return fail(400, "请先在设置的模型页面配置并选择模型，再发送消息", "MODEL_NOT_CONFIGURED")

    running = ctx.running.get(thread_id)
    if running and not running.done():
        from app.bootstrap import _get_cached_request
        cached = _get_cached_request(thread_id, request_id) if request_id else None
        if not cached or not cached.get("async_event"):
            return fail(409, "该会话正在处理消息，请等待完成或先停止", "THREAD_BUSY")

    accept = request.headers.get("accept", "")
    if "text/event-stream" in accept:
        return StreamingResponse(
            _chat_sse(request, ctx, thread_id, user_msg, model, request_id, mode),
            media_type="text/event-stream; charset=utf-8",
            headers={"Cache-Control": "no-cache", "Connection": "close"},
        )
    return await _chat_json(ctx, thread_id, user_msg, model, request_id, mode)


def _messages_hash(messages) -> str:
    import hashlib
    raw = json.dumps(messages, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


async def _chat_json(ctx, thread_id, user_msg, model, request_id, mode="code"):
    """非流式：直接 await agent.run。"""
    from app.bootstrap import _cache_request, _get_cached_request
    cached = _get_cached_request(thread_id, request_id) if request_id else None
    waited = bool(cached and cached.get("async_event") and not cached["async_event"].is_set())
    if cached and cached.get("async_event"):
        await cached["async_event"].wait()
    result = (cached or {}).get("result")
    if waited and result and (result.get("stopped") or result.get("error")):
        if result.get("stopped"):
            return fail(499, "任务已被终止（/api/stop）", "CANCELLED")
        from app.errors import friendly_error_message
        return fail(502, friendly_error_message(result["error"]), "MODEL_ERROR")
    if result is not None and not result.get("error") and not result.get("stopped"):
        return ok(result)
    running = ctx.running.get(thread_id)
    if running and not running.done():
        return fail(409, "该会话正在处理消息，请等待完成或先停止", "THREAD_BUSY")
    err = ctx.ensure_agent()
    entry = {"async_event": asyncio.Event()}
    if request_id:
        cached = _cache_request(thread_id, request_id, entry)
        if cached is None:
            return fail(503, "幂等请求缓存已满，请稍后重试", "REQUEST_CACHE_FULL")
        if cached is not entry:
            await cached["async_event"].wait()
            result = cached.get("result")
            if result and result.get("stopped"):
                return fail(499, "任务已被终止（/api/stop）", "CANCELLED")
            if result and result.get("error"):
                from app.errors import friendly_error_message
                return fail(502, friendly_error_message(result["error"]), "MODEL_ERROR")
            return ok(result) if result is not None else fail(
                503, "请求结果暂不可用，请稍后重试", "REQUEST_RESULT_UNAVAILABLE")
    async def execute():
        if err:
            return await _fallback_chat(ctx, user_msg, err, model=model)
        try:
            result = await await_engine(ctx.agent.run(thread_id, user_msg, model=model, mode=mode))
            return ok(result)
        except Exception as exc:
            logger.info("[chat] %s: %s", type(exc).__name__, exc)
            return await _fallback_chat(ctx, user_msg, str(exc), model=model)
    task = asyncio.create_task(execute())
    ctx.running[thread_id] = task  # 登记：/api/stop 可取消非流式任务
    try:
        response = await task
        payload = json.loads(response.body)
        entry["result"] = (payload.get("data") or {}) if payload.get("ok") else {"error": payload.get("error", "模型调用失败")}
        return response
    except asyncio.CancelledError:
        entry["result"] = {"stopped": True}
        return fail(499, "任务已被终止（/api/stop）", "CANCELLED")
    except Exception as exc:  # noqa: BLE001
        entry["result"] = {"error": str(exc)}
        raise
    finally:
        entry["async_event"].set()
        if ctx.running.get(thread_id) is task:
            ctx.running.pop(thread_id, None)


async def _fallback_chat(ctx, user_msg, reason, model=None):
    """引擎异常降级：纯聊天（保留人设 prompt）。"""
    try:
        prompt = ctx.svc.build_fallback_prompt(user_msg)
        from app.config.models import configured_default_model
        reply = await asyncio.to_thread(ctx.svc.call_deepseek, prompt, model or configured_default_model())
        return ok({"reply": reply, "degraded": True, "degrade_reason": reason})
    except Exception as exc:  # noqa: BLE001
        return fail(502, f"引擎与降级均失败：{exc}", "INTERNAL_ERROR")


async def _chat_sse(request, ctx, thread_id, user_msg, model, request_id, mode="code"):
    """SSE 流式 async generator：token/reasoning 增量，trace 实时，心跳，幂等缓存。"""
    from app.bootstrap import _cache_request, _get_cached_request

    # 重试只订阅原请求的结果，不创建第二次执行。
    cached = _get_cached_request(thread_id, request_id) if request_id else None
    waited = False
    if cached and cached.get("async_event"):
        event = cached["async_event"]
        waited = not event.is_set()
        while not event.is_set():
            try:
                await asyncio.wait_for(event.wait(), _HEARTBEAT_S)
            except asyncio.TimeoutError:
                yield b": ping\n\n"
    cached_result = (cached or {}).get("result") or {}
    if waited or (cached and "result" in cached and not cached_result.get("error") and not cached_result.get("stopped")):
        result = cached_result
        if result.get("error"):
            from app.errors import friendly_error_message
            yield sse_frame({"type": "error", "error": friendly_error_message(result["error"])})
            return
        if result.get("stopped"):
            yield sse_frame({"type": "done", "stopped": True})
            return
        if result.get("pending"):
            yield sse_frame({"type": "pending", "tool_call": result.get("tool_call") or {},
                             "task": result.get("task"), "approval_id": result.get("approval_id")})
            return
        if result.get("reply"):
            yield sse_frame({"type": "token", "content": result["reply"]})
        yield sse_frame({"type": "done", **_done_fields(result), "cached": True})
        return

    running = ctx.running.get(thread_id)
    if running and not running.done():
        yield sse_frame({"type": "error", "error": "该会话正在处理消息，请等待完成或先停止"})
        return

    loop = asyncio.get_event_loop()
    q: asyncio.Queue = asyncio.Queue()

    def on_token(text: str) -> None:
        loop.call_soon_threadsafe(q.put_nowait, ("token_reset" if text == "" else "token", text))

    def on_reasoning(text: str) -> None:
        loop.call_soon_threadsafe(q.put_nowait, ("reasoning_reset" if text == "" else "reasoning", text))

    err = ctx.ensure_agent()
    if err:
        yield sse_frame({"type": "error", "error": err})
        return
    agent = ctx.agent
    # 2026-09-22 安全止血：注入 API Key 角色，供工具执行层权限检查

    # trace 快照（run 启动前）
    sent_keys = set()
    for e in agent.tracer.events():
        if e.get("thread_id") == thread_id:
            sent_keys.add((e.get("event"), e.get("ts")))

    def drain_trace() -> list:
        fresh = [e for e in agent.tracer.events()
                 if e.get("thread_id") == thread_id
                 and (e.get("event"), e.get("ts")) not in sent_keys]
        for e in fresh:
            sent_keys.add((e.get("event"), e.get("ts")))
        return fresh

    done_event = asyncio.Event()
    entry = {"async_event": done_event}
    if request_id:
        cached = _cache_request(thread_id, request_id, entry)
        if cached is None:
            yield sse_frame({"type": "error", "error": "幂等请求缓存已满，请稍后重试"})
            return
        if cached is not entry:
            event = cached["async_event"]
            while not event.is_set():
                try:
                    await asyncio.wait_for(event.wait(), _HEARTBEAT_S)
                except asyncio.TimeoutError:
                    yield b": ping\n\n"
            result = cached.get("result") or {}
            if result.get("error"):
                from app.errors import friendly_error_message
                yield sse_frame({"type": "error", "error": friendly_error_message(result["error"])})
            elif result.get("stopped"):
                yield sse_frame({"type": "done", "stopped": True})
            elif result.get("pending"):
                yield sse_frame({"type": "pending", "tool_call": result.get("tool_call") or {},
                                 "task": result.get("task"), "approval_id": result.get("approval_id")})
            else:
                if result.get("reply"):
                    yield sse_frame({"type": "token", "content": result["reply"]})
                yield sse_frame({"type": "done", **_done_fields(result), "cached": True})
            return

    task = asyncio.create_task(await_engine(agent.run(
        thread_id, user_msg, stream=True,
        on_token=on_token, on_reasoning=on_reasoning, model=model, mode=mode)))
    ctx.running[thread_id] = task

    max_run_s = float(os.environ.get("SA_SSE_MAX_RUN", "0"))
    started = loop.time()
    last_write = loop.time()
    last_drain = loop.time()
    client_gone = False

    def _write(payload: dict) -> bytes:
        return sse_frame(payload)

    try:
        while not task.done():
            if max_run_s > 0 and loop.time() - started > max_run_s:
                task.cancel()
                yield _write({"type": "error",
                              "error": f"引擎运行超时（>{max_run_s:.0f}s），已终止。"})
                return
            if loop.time() - last_drain > 0.15:
                fresh = drain_trace()
                last_drain = loop.time()
                if fresh:
                    yield _write({"type": "trace", "events": fresh})
                    last_write = loop.time()
            try:
                kind, text = await asyncio.wait_for(q.get(), timeout=0.2)
            except asyncio.TimeoutError:
                if not client_gone and loop.time() - last_write > _HEARTBEAT_S:
                    yield b": ping\n\n"
                    last_write = loop.time()
                continue
            if kind == "token":
                yield _write({"type": "token", "content": text})
            elif kind == "token_reset":
                yield _write({"type": "token_reset"})
            elif kind == "reasoning":
                yield _write({"type": "reasoning", "content": text})
            elif kind == "reasoning_reset":
                yield _write({"type": "reasoning_reset"})
            last_write = loop.time()

        fresh = drain_trace()
        if fresh:
            yield _write({"type": "trace", "events": fresh})
        result = task.result() or {}
        if result.get("error"):
            raise RuntimeError(result["error"])
        entry["result"] = result
        done_event.set()

        if result.get("pending"):
            yield _write({"type": "pending",
                          "tool_call": result.get("tool_call") or {},
                          "task": result.get("task"),
                          "approval_id": result.get("approval_id")})
            try:
                from app.ws_manager import bus
                bus.publish("hitl", {
                    "thread_id": thread_id,
                    "tool_call": result.get("tool_call") or {},
                    "approval_id": result.get("approval_id"),
                    "task": result.get("task"), "ts": time.time()})
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                from app.integration import record_chat_request
                if ctx.svc.replay_manager:
                    record_chat_request(ctx.svc.replay_manager, thread_id,
                                        user_msg,
                                        assistant_output=result.get("reply", ""))
            except Exception:  # noqa: BLE001
                pass
            yield _write({"type": "done", **_done_fields(result),
                          "duration_s": round(loop.time() - started, 2)})
    except asyncio.CancelledError:
        # 用户停止 / 客户端断开
        if not task.done():
            task.cancel()
        stopped = {"reply": "", "stopped": True}
        entry["result"] = stopped
        done_event.set()
        yield _write({"type": "done", "stopped": True})
        return
    except Exception as exc:  # noqa: BLE001
        entry["result"] = {"reply": "", "error": str(exc)}
        done_event.set()
        client_gone = True  # 连接断开（yield 抛异常）
        logger.info("[sse-error:%s] %s\n%s", thread_id[-8:], exc,
                    traceback.format_exc())
        try:
            # 2026-09-22 安全止血：用户友好错误提示，不暴露原始技术异常字符串
            from app.errors import friendly_error_message
            logger.error("[sse-error:%s] %s\n%s", thread_id[-8:], exc,
                         traceback.format_exc())
            yield _write({"type": "error", "error": friendly_error_message(exc)})
        except Exception:
            pass  # 客户端已断开，无法写入
    finally:
        entry.setdefault("result", {"stopped": True})
        done_event.set()
        # 客户端断开/异常退出时取消后台任务，避免 LLM 继续消耗 token
        if not task.done():
            task.cancel()
        if ctx.running.get(thread_id) is task:
            ctx.running.pop(thread_id, None)


def _done_fields(result: dict) -> dict:
    """done 帧字段（权威最终回复 + 各机制产物）。"""
    return {
        "reply": result.get("reply"),
        "tools_used": result.get("tools_used", []),
        "tool_calls": result.get("tool_calls", []),
        "images": result.get("images", []),
        "step_count": result.get("step_count"),
        "degraded": result.get("degraded"),
        "memories_used": result.get("memories_used", 0),
        "thinking_logs": result.get("thinking_logs", []),
        "skills_used": result.get("skills_used", []),
        "engine_warns": result.get("engine_warns", []),
        "plan": result.get("plan", []),
        "execution": result.get("execution"),
        "a2a_delegations": result.get("a2a_delegations", []),
        # 用量/性能（本地与 API 同口径，前端消息底部状态标识）
        "total_tokens": result.get("total_tokens"),
        "input_tokens": result.get("input_tokens"),
        "cache_read_tokens": result.get("cache_read_tokens"),
        "cache_hit_rate": result.get("cache_hit_rate"),
    }


# ============================================================================
# 审批回执 / 黄金用例起草
# ============================================================================

async def handle_resume(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/resume —— 审批回执（human-in-the-loop）。"""
    body = await body_json(request)
    thread_id = str(body.get("thread_id") or "default")
    decision = body.get("decision") or "approve"
    note = body.get("note")
    approval_id = body.get("approval_id") or ""
    if not isinstance(approval_id, str):
        return fail(400, "approval_id 必须是字符串", "INVALID_PARAM")
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    try:
        result = await await_engine(ctx.agent.resume(
            thread_id, decision=decision, note=note, approval_id=approval_id,
        ))
        return ok(result)
    except Exception as exc:  # noqa: BLE001
        return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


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
        await await_engine(ctx.agent.clear_session(thread_id))
        from app.chat_history import clear_thread_messages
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
    from app.settings_store import save_runtime_settings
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
        result = await await_engine(ctx.agent.rollback_thread(thread_id, index))
        return ok(result)
    except BlockingIOError as exc:
        return fail(409, str(exc), "THREAD_BUSY")
    except Exception as exc:  # noqa: BLE001
        return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


# ============================================================================
# 程序（Agent 即编译器）控制端点
# ============================================================================

async def handle_program(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/program —— 程序注册表 + 路由状态/预览。"""
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    agent = ctx.agent
    thread_id = request.query_params.get("thread_id")
    async def snapshot():
        session = await agent.program_session(thread_id) if thread_id else None
        programs = agent.list_programs()
        out = {"routing_enabled": bool(getattr(agent, "enable_program_routing", False)),
               "routing_env": os.environ.get("SA_PROGRAM_ROUTING", "0"),
               "programs": programs, "count": len(programs), "session": session}
        msg = request.query_params.get("message")
        if msg:
            out["route_preview"] = agent._route_program(msg)
        return out
    try:
        out = await await_engine(snapshot())
    except sqlite3.Error as exc:
        logger.warning("[program] 读取会话检查点失败: %s", exc)
        return fail(503, "检查点读取失败，请重试", "RECOVERY_LOAD_FAILED")
    session = out["session"]
    download = request.query_params.get("download")
    if download:
        if not session or download not in {a["path"] for a in session["artifacts"]}:
            return fail(404, "文件不属于当前任务的实际产物", "NOT_FOUND")
        from app.program.lifecycle import workspace_file
        try:
            path = workspace_file(download, session["workdir"])
        except ValueError as exc:
            return fail(400, str(exc), "INVALID_PARAM")
        return FileResponse(path, filename=path.name)
    return ok(out)


async def handle_program_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/program —— register/set_routing/route/run/baseline/amortize/produce。"""
    body = await body_json(request)
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    agent = ctx.agent
    action = body.get("action")

    if action in ("save_session", "inspect_artifact"):
        if ctx.user_role != "admin":
            return fail(403, "此操作需要管理员权限", "FORBIDDEN")
        tid = str(body.get("thread_id") or "").strip()
        if not tid:
            return fail(400, "需提供当前会话 thread_id", "INVALID_PARAM")
        running = ctx.running.get(tid)
        if running and not running.done():
            return fail(409, "任务仍在执行，请完成后再检查产物", "THREAD_BUSY")
        try:
            if action == "save_session":
                paths = body.get("artifact_paths")
                expected = body.get("expected_sha256")
                query_digest = body.get("query_sha256")
                app_sha256s = body.get("app_sha256s")
                if (not isinstance(paths, list) or not all(isinstance(p, str) for p in paths)
                        or (expected is not None and not isinstance(expected, dict))
                        or (query_digest is not None and not isinstance(query_digest, str))
                        or (app_sha256s is not None and (not isinstance(app_sha256s, list)
                                                         or not all(isinstance(digest, str) for digest in app_sha256s)))):
                    return fail(400, "产物路径和检查摘要格式无效", "INVALID_PARAM")
                return ok(await await_engine(agent.save_session_program(tid, paths, expected, query_digest, app_sha256s)))
            view = await await_engine(agent.program_session(tid))
            raw = body.get("path")
            if not isinstance(raw, str):
                return fail(400, "path 须为文件路径字符串", "INVALID_PARAM")
            if raw not in {a["path"] for a in view["artifacts"]}:
                return fail(404, "未找到本轮实际产物", "NOT_FOUND")
            from app.program.lifecycle import file_digest, workspace_file
            path = workspace_file(raw, view["workdir"])
            def _inspect_artifact():
                try:
                    with path.open(encoding="utf-8-sig") as stream:
                        content = stream.read(12001)
                    binary = "\x00" in content
                except UnicodeDecodeError:
                    content, binary = "", True
                return {"path": str(path), "sha256": file_digest(path),
                        "size": path.stat().st_size,
                        "content": "" if binary else content[:12000], "binary": binary,
                        "truncated": len(content) > 12000}
            return ok(await asyncio.to_thread(_inspect_artifact))
        except (ValueError, OSError) as exc:
            return fail(400, str(exc), "INVALID_PARAM")

    if action == "register":
        src = body.get("artifact") or body.get("path")
        if src is None:
            return fail(400, "register 需提供 artifact(dict) 或 path(str)", "INVALID_PARAM")
        try:
            pid = agent.register_program(src)
        except Exception as exc:  # noqa: BLE001
            return fail(400, f"register 失败：{exc}", "INVALID_PARAM")
        return ok({"id": pid, "routing_enabled": bool(agent.enable_program_routing)})

    if action == "get":
        art = agent._programs.get(body.get("program_id"))
        if art is None:
            return fail(404, "程序未在册", "NOT_FOUND")
        return ok({"id": art.id, "artifact": art.model_dump(mode="json")})

    if action == "delete":
        pid = body.get("program_id")
        if not pid:
            return fail(400, "delete 需提供 program_id", "INVALID_PARAM")
        out = agent.unregister_program(pid)
        return ok(out) if out.get("ok") else fail(404, "未找到", "NOT_FOUND")

    if action == "set_enabled":
        pid = body.get("program_id")
        if not pid:
            return fail(400, "set_enabled 需提供 program_id", "INVALID_PARAM")
        out = agent.set_program_enabled(pid, bool(body.get("enabled", False)))
        return ok(out) if out.get("ok") else fail(400, out.get("error", "操作失败"), "INVALID_PARAM")

    if action == "update_match":
        pid = body.get("program_id")
        if not pid:
            return fail(400, "update_match 需提供 program_id", "INVALID_PARAM")
        kw, rx = body.get("keywords"), body.get("regex")
        if kw is not None and not isinstance(kw, list):
            return fail(400, "keywords 须为字符串数组", "INVALID_PARAM")
        if rx is not None and not isinstance(rx, str):
            return fail(400, "regex 须为字符串", "INVALID_PARAM")
        out = agent.update_program_match(pid, keywords=kw, regex=rx)
        return ok(out) if out.get("ok") else fail(404, "未找到", "NOT_FOUND")

    if action == "set_routing":
        now = agent.set_program_routing(bool(body.get("enabled", False)))
        return ok({"enabled": bool(now),
                   "note": "路由前置仅对未运行中的新请求生效"})

    if action == "route":
        try:
            return ok({"program_id": agent._route_program(body.get("message") or "")})
        except Exception as exc:  # noqa: BLE001
            return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")

    if action in ("run", "baseline"):
        pid = body.get("program_id")
        if not pid:
            return fail(400, f"{action} 需提供 program_id", "INVALID_PARAM")
        arguments = body.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            return fail(400, "arguments 须为对象", "INVALID_PARAM")
        coro = (agent.run_program if action == "run" else agent.run_baseline)(
            pid, str(body.get("thread_id") or "default"),
            body.get("message") or "", model=body.get("model"),
            **({"arguments": arguments} if action == "run" else {}))
        try:
            result = await asyncio.wait_for(await_engine(coro), _API_RUN_TIMEOUT)
            return ok(result)
        except Exception as exc:  # noqa: BLE001
            return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")

    if action == "debug_run":
        art_dict = body.get("artifact")
        if art_dict is None:
            art = agent._programs.get(body.get("program_id"))
            if art is None:
                return fail(404, "程序未在册（也可直接传当前画布 artifact）", "NOT_FOUND")
            art_dict = art.model_dump(mode="json")
        query = body.get("message") or body.get("query") or ""
        try:
            from app.program.debug_run import run_workflow_debug
            result = await asyncio.wait_for(
                await_engine(run_workflow_debug(agent, art_dict, query,
                                   max_steps=int(body.get("max_steps", _DEFAULT_MAX_STEPS)))),
                _API_RUN_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
        return ok(result)

    if action == "amortize":
        pid = body.get("program_id")
        if not pid:
            return fail(400, "amortize 需提供 program_id", "INVALID_PARAM")
        try:
            curve = agent.amortize_program(
                pid, runs=int(body.get("runs", 10)),
                compile_cost=int(body.get("compile_cost", 0) or 0),
                loop_per_run=(int(body["loop_per_run"])
                              if body.get("loop_per_run") is not None else None))
            return ok(curve)
        except Exception as exc:  # noqa: BLE001
            return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")

    if action == "produce":
        task = body.get("task") or body.get("message") or ""
        if not task:
            return fail(400, "produce 需提供 task", "INVALID_PARAM")
        try:
            if bool(body.get("run", False)):
                coro = agent.produce_and_run(
                    task, tools=body.get("tools"), model=body.get("model"),
                    run_thread_id=str(body.get("run_thread") or body.get("thread_id") or "default"),
                    run_user_message=body.get("run_message") or task,
                    register=bool(body.get("register", False)))
            else:
                coro = agent.produce_program(
                    task, tools=body.get("tools"), model=body.get("model"),
                    register=bool(body.get("register", False)))
            result = await asyncio.wait_for(await_engine(coro), _API_RUN_TIMEOUT)
            return ok(result)
        except Exception as exc:  # noqa: BLE001
            return fail(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")

    return fail(400, f"未知 action：{action!r}", "INVALID_PARAM")


# ============================================================================
# RAG 检索管理
# ============================================================================

async def _rag_components():
    from app.integration import get_integration_state
    from app.rag.document_manager import get_document_manager
    return await asyncio.to_thread(
        lambda: (get_integration_state().get("rag_pipeline"), get_document_manager()))


async def handle_rag_documents(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/rag/documents —— 知识库文档列表。"""
    pipeline, doc_mgr = await _rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    try:
        def _list_documents():
            docs = doc_mgr.list_documents()
            total_chunks = pipeline.count_chunks()
            return docs, total_chunks
        docs, total_chunks = await asyncio.to_thread(_list_documents)
        return ok({"documents": docs, "total": len(docs),
                   "total_chunks": total_chunks,
                   "backend": getattr(pipeline, "vector_store_type", "unknown")})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


async def handle_rag_document_detail(request: Request, doc_id: str,
                                     ctx=Depends(get_auth_ctx)):
    """GET /api/rag/documents/{id} —— 文档详情 + 分块。"""
    pipeline, doc_mgr = await _rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    doc = await asyncio.to_thread(doc_mgr.get_document, doc_id)
    if doc is None:
        return fail(404, f"文档不存在: {doc_id}", "NOT_FOUND")
    chunks = []
    try:
        found = await asyncio.to_thread(pipeline.search_by_metadata, {"doc_id": doc_id})
        for r in found:
            chunks.append({"id": r.id, "text": r.text[:200],
                           "metadata": r.metadata})
    except Exception:  # noqa: BLE001
        pass
    return ok({"document": doc, "chunks": chunks, "chunk_count": len(chunks)})


async def handle_rag_delete_document(request: Request, doc_id: str,
                                     ctx=Depends(get_auth_ctx)):
    """DELETE /api/rag/documents/{id} —— 删除文档及向量分块。"""
    pipeline, doc_mgr = await _rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    doc = await asyncio.to_thread(doc_mgr.get_document, doc_id)
    if doc is None:
        return fail(404, f"文档不存在: {doc_id}", "NOT_FOUND")
    def _delete_document():
        try:
            pipeline.delete_by_metadata({"doc_id": doc_id})
        except Exception:  # noqa: BLE001
            pass
        doc_mgr.delete_document(doc_id)
        fp = doc_mgr.get_docs_dir() / f"{doc_id}_{doc.get('filename', '')}"
        if fp.exists():
            fp.unlink()
    await asyncio.to_thread(_delete_document)
    return ok({"deleted": doc_id})


async def handle_rag_reindex(request: Request, doc_id: str,
                             ctx=Depends(get_auth_ctx)):
    """POST /api/rag/documents/{id}/reindex —— 重新向量化。"""
    pipeline, doc_mgr = await _rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    doc = await asyncio.to_thread(doc_mgr.get_document, doc_id)
    if doc is None:
        return fail(404, f"文档不存在: {doc_id}", "NOT_FOUND")
    fp = doc_mgr.get_docs_dir() / f"{doc_id}_{doc.get('filename', '')}"
    if not await asyncio.to_thread(fp.exists):
        return fail(400, "文件不存在，无法重新向量化", "INVALID_STATE")
    def _reindex_document():
        content = doc_mgr.parse_file(str(fp))
        try:
            pipeline.delete_by_metadata({"doc_id": doc_id})
        except Exception:  # noqa: BLE001
            pass
        chunk_count = pipeline.add_documents(
            [content], ids=[doc_id],
            metadata=[{"filename": doc.get("filename"), "doc_id": doc_id}])
        doc_mgr.update_document(doc_id, status="ready", chunk_count=chunk_count)
        return chunk_count
    chunk_count = await asyncio.to_thread(_reindex_document)
    return ok({"doc_id": doc_id, "chunk_count": chunk_count})


async def handle_rag_search(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/rag/search?q=&top_k=5 —— 检索知识库。"""
    pipeline, _ = await _rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    query = request.query_params.get("q", "")
    if not query:
        return fail(400, "缺少 q 参数", "INVALID_PARAM")
    try:
        top_k = int(request.query_params.get("top_k", "5"))
        if not 1 <= top_k <= 100:
            return fail(400, "top_k 需在 1-100 之间", "INVALID_PARAM")
        results = await asyncio.to_thread(pipeline.search, query, top_k=top_k)
        from dataclasses import asdict
        records = [asdict(record) for record in results.records]
        return ok({"query": query, "results": records, "contexts": results.contexts, "count": len(records)})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


async def handle_rag_add(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/rag/documents —— 添加纯文本文档。"""
    body = await body_json(request)
    pipeline, doc_mgr = await _rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    content = body.get("content", "")
    if not content:
        return fail(400, "缺少 content 字段", "INVALID_PARAM")
    filename = body.get("filename", "text_input.txt")
    metadata = body.get("metadata", {})
    def _add_document():
        doc = doc_mgr.add_document(
            filename=filename, content=content,
            file_size=len(content.encode("utf-8")), file_type=".txt",
            metadata=metadata)
        doc_mgr.update_document(doc["id"], status="indexing")
        chunk_count = pipeline.add_documents(
            [content], ids=[doc["id"]],
            metadata=[{"filename": filename, "doc_id": doc["id"], **metadata}])
        doc_mgr.update_document(doc["id"], status="ready", chunk_count=chunk_count)
        return doc["id"], chunk_count
    doc_id, chunk_count = await asyncio.to_thread(_add_document)
    return ok({"doc_id": doc_id, "chunk_count": chunk_count})


async def handle_rag_upload(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/rag/upload —— multipart 上传文件到知识库。"""
    pipeline, doc_mgr = await _rag_components()
    if pipeline is None:
        return fail(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
    try:
        form = await request.form()
        uploads = [v for v in form.values() if getattr(v, "filename", None)]
        if not uploads:
            return fail(400, "缺少 file 字段", "INVALID_PARAM")
        up = uploads[0]
        file_data = await up.read()
        # 2026-09-22 安全止血：上传大小上限 25MB，防 OOM
        _RAG_MAX_BYTES = 25 * 1024 * 1024
        if len(file_data) > _RAG_MAX_BYTES:
            return fail(413, f"文件超过 25MB 上限（当前 {len(file_data) // 1024 // 1024}MB）", "FILE_TOO_LARGE")
        # 路径遍历防护：只取文件名部分，防止 ../../evil.dll 跳出 docs 目录
        filename = Path(up.filename or "uploaded_file").name
        if not file_data:
            return fail(400, "文件内容为空", "INVALID_PARAM")
        metadata = {}
        if form.get("metadata"):
            try:
                metadata = json.loads(form["metadata"])
            except Exception:  # noqa: BLE001
                pass
        def _index_upload():
            doc = doc_mgr.add_document(
                filename=filename, content="", file_size=len(file_data),
                file_type=Path(filename).suffix.lower())
            save_path = doc_mgr.get_docs_dir() / f"{doc['id']}_{filename}"
            save_path.write_bytes(file_data)
            doc_mgr.update_document(doc["id"], status="indexing")
            text_content = doc_mgr.parse_file(str(save_path))
            if not text_content:
                doc_mgr.update_document(doc["id"], status="error",
                                        error="文件解析失败或内容为空")
                return None, 0, 0
            chunk_count = pipeline.add_documents(
                [text_content], ids=[doc["id"]],
                metadata=[{"filename": filename, "doc_id": doc["id"], **metadata}])
            doc_mgr.update_document(doc["id"], status="ready",
                                    chunk_count=chunk_count,
                                    content_length=len(text_content))
            return doc["id"], chunk_count, len(text_content)
        doc_id, chunk_count, content_length = await asyncio.to_thread(_index_upload)
        if not doc_id:
            return fail(400, "文件解析失败或内容为空", "PARSE_ERROR")
        return ok({"doc_id": doc_id, "filename": filename,
                   "size": len(file_data), "chunk_count": chunk_count,
                   "content_length": content_length,
                   "file_type": Path(filename).suffix.lower()})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


async def handle_rag_document_update(request: Request, doc_id: str,
                                     ctx=Depends(get_auth_ctx)):
    """PUT /api/rag/documents/{id} —— 更新文档元数据。"""
    body = await body_json(request)
    _, doc_mgr = await _rag_components()
    doc = await asyncio.to_thread(doc_mgr.get_document, doc_id)
    if doc is None:
        return fail(404, f"文档不存在: {doc_id}", "NOT_FOUND")
    update_fields = {}
    for f in ("filename", "description", "tags"):
        if f in body:
            update_fields[f] = body[f]
    if isinstance(body.get("metadata"), dict):
        meta = doc.get("metadata", {}) or {}
        meta.update(body["metadata"])
        update_fields["metadata"] = meta
    if not update_fields:
        return fail(400, "没有提供要更新的字段", "INVALID_PARAM")
    updated = await asyncio.to_thread(doc_mgr.update_document, doc_id, **update_fields)
    if updated is None:
        return fail(404, f"文档不存在: {doc_id}", "NOT_FOUND")
    return ok({"document": updated, "updated_fields": list(update_fields.keys())})


# ============================================================================
# 多智能体编排
# ============================================================================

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
        result = await await_engine(orchestrator.run(task, thread_id="orch_" + __import__("uuid").uuid4().hex))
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
