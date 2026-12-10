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



# --- 领域拆分路由统一聚合（保持 app.api_chat.* 100% 向后兼容） ---
from app.api.chat_control import (  # noqa: E402, F401
    handle_clear,
    handle_golden_draft,
    handle_golden_draft_action,
    handle_groups,
    handle_rollback,
    handle_stop,
    handle_tools,
    handle_trace,
)
from app.api.program import (  # noqa: E402, F401
    handle_program,
    handle_program_post,
)
from app.api.rag import (  # noqa: E402, F401
    _rag_components,
    handle_rag_add,
    handle_rag_delete_document,
    handle_rag_document_detail,
    handle_rag_document_update,
    handle_rag_documents,
    handle_rag_reindex,
    handle_rag_search,
    handle_rag_upload,
)
from app.api.orchestration import (  # noqa: E402, F401
    handle_orchestration_agents,
    handle_orchestration_history_delete,
    handle_orchestration_history_detail,
    handle_orchestration_history_list,
    handle_orchestration_modes,
    handle_orchestration_run,
)
