# -*- coding: utf-8 -*-
"""A2A 协议 / 生态发现 域 HTTP 路由（原生 FastAPI）。"""
import asyncio
import time

from fastapi import Depends, Request
from fastapi.responses import StreamingResponse

from app.http_utils import fail, get_auth_ctx, ok, sse_frame


def _check_bearer(request, ctx) -> bool:
    """A2A RPC 鉴权：未配置 token 放行，配置了必须匹配。"""
    tok = ctx.a2a_token
    if not tok:
        return True
    return request.headers.get("authorization", "") == f"Bearer {tok}"


async def handle_a2a_rpc(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /a2a —— A2A 1.0 JSON-RPC 端点。"""
    body = await request.json()
    if not isinstance(body, dict):
        return fail(400, "body 必须是 JSON 对象", "INVALID_PARAM")
    rpc_id = body.get("id", "1")
    if not _check_bearer(request, ctx):
        # 契约：JSON-RPC 错误走 envelope（HTTP 200 + error.code）
        return ok({"jsonrpc": "2.0", "id": rpc_id,
                   "error": {"code": -32000,
                             "message": "未授权：缺少或错误的 A2A Token"}})
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")

    method, params = body.get("method"), body.get("params") or {}
    if not method:
        return ok({"jsonrpc": "2.0", "id": rpc_id,
                   "error": {"code": -32600, "message": "缺少 method"}})

    loop = asyncio.get_event_loop()
    md = params.get("metadata") or {}
    sender = md.get("sender") or params.get("sender") or "对端 Agent"
    sender_id = md.get("senderId") or params.get("senderId") or sender

    async def _async_executor(message: str) -> dict:
        import uuid as _uuid
        tid = "a2a-" + _uuid.uuid4().hex[:12]
        res = await ctx.agent.run(tid, message, model=ctx.agent.model)
        reply = res.get("reply") or res.get("error") or ""
        transcript = None
        try:
            sess = ctx.agent.sessions.get(tid)
            if sess is not None:
                import json as _json
                transcript = _json.loads(
                    _json.dumps(sess.messages, ensure_ascii=False, default=str))
        except Exception:  # noqa: BLE001
            transcript = None
        try:
            from app.a2a_inbox import add_inbound
            add_inbound(sender=sender, sender_id=sender_id,
                        content=message, thread_id=tid)
        except Exception:  # noqa: BLE001
            pass
        try:
            from app import chat_history
            chat_history.save_thread(tid, (message or "A2A 入站消息")[:40],
                                     int(time.time()),
                                     transcript if transcript is not None else [])
        except Exception:  # noqa: BLE001
            pass
        return {"reply": reply, "thread_id": tid, "transcript": transcript}

    def sync_executor(message: str) -> dict:
        return asyncio.run_coroutine_threadsafe(
            _async_executor(message), loop).result(timeout=300)

    want_sse = ("text/event-stream" in request.headers.get("accept", "")) or \
        bool(params.get("capabilities", {}).get("streaming"))

    if method == "SendMessage" and want_sse:
        return StreamingResponse(
            _a2a_send_sse(loop, params, rpc_id, sync_executor),
            media_type="text/event-stream; charset=utf-8")
    if method == "SubscribeToTask" and want_sse:
        return StreamingResponse(
            _a2a_subscribe(params, rpc_id),
            media_type="text/event-stream; charset=utf-8")

    return ok(ctx.svc.dispatch(method, params, executor=sync_executor,
                               id_=rpc_id))


async def _a2a_send_sse(loop, params, rpc_id, sync_executor):
    """SendMessage SSE：message_send 在 executor 线程跑，状态帧经 queue 下发。"""
    from app.a2a_server import message_send
    event_q: asyncio.Queue = asyncio.Queue()

    def on_event(payload: dict) -> None:
        event_q.put_nowait(payload)

    def worker():
        return message_send(params, executor=sync_executor,
                            on_event=on_event, id_=rpc_id)

    task = loop.run_in_executor(None, worker)
    try:
        while not task.done():
            try:
                ev = await asyncio.wait_for(event_q.get(), timeout=0.5)
                yield sse_frame(ev)
            except asyncio.TimeoutError:
                pass
        # 补发残余事件
        while not event_q.empty():
            yield sse_frame(event_q.get_nowait())
        await task
    except asyncio.CancelledError:
        task.cancel()
        raise


async def _a2a_subscribe(params, rpc_id):
    """SubscribeToTask SSE：轮询任务状态，变化推帧，终态/120s 超时断开。"""
    from app.a2a_server import read_task
    task_id = params.get("id") or params.get("taskId")
    if not task_id:
        yield sse_frame({"jsonrpc": "2.0", "id": rpc_id,
                         "error": {"code": -32602, "message": "缺少 task id"}})
        return
    if read_task(task_id) is None:
        yield sse_frame({"jsonrpc": "2.0", "id": rpc_id,
                         "error": {"code": -32001,
                                   "message": f"task {task_id} 不存在"}})
        return
    terminal = {"completed", "failed", "canceled", "rejected"}
    last_state, deadline = None, time.monotonic() + 120.0
    while True:
        task = read_task(task_id)
        if task is None:
            break
        state = task.get("status", {}).get("state")
        if state != last_state:
            yield sse_frame({"type": "task", "task": task})
            last_state = state
        if state in terminal or time.monotonic() > deadline:
            break
        await asyncio.sleep(0.5)


async def handle_a2a_directory_get(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/a2a —— 生态伙伴目录 + 本机实例自描述。"""
    try:
        from app.a2a_server import PROTOCOL_VERSION
        import os
        agents = ctx.svc.A2ARegistry().list()
        base = f"http://{ctx.host}:{ctx.port}"
        return ok({
            "agents": agents, "count": len(agents),
            "self_id": f"{ctx.host}:{ctx.port}", "enabled": True,
            "agent_card_url": f"{base}/.well-known/agent-card.json",
            "a2a_endpoint": f"{base}/a2a",
            "protocol_version": PROTOCOL_VERSION,
            "token_configured": bool(os.environ.get("SA_A2A_TOKEN")),
        })
    except Exception as exc:  # noqa: BLE001
        return fail(500, str(exc), "INTERNAL_ERROR")


async def handle_a2a_directory_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/a2a —— 拉取远程 AgentCard 并登记。"""
    body = await request.json()
    card_url = str(body.get("card_url") or "").strip()
    if not card_url:
        return fail(400, "card_url 不能为空", "INVALID_PARAM")
    if not card_url.lower().startswith("http"):
        return fail(400, "card_url 必须是 http(s) 地址", "INVALID_PARAM")
    try:
        from urllib.parse import urlparse as _up
        from app.a2a_client import fetch_agent_card
        card = fetch_agent_card(card_url)
        registry = ctx.svc.A2ARegistry()
        existing = next((e for e in registry.list()
                         if e.get("card_url") == card_url), None)
        if existing is not None:
            agent_id = existing["id"]
        else:
            url_field = card.get("url")
            if not url_field and card.get("supportedInterfaces"):
                url_field = card["supportedInterfaces"][0].get("url")
            agent_id = (_up(url_field).netloc if url_field else _up(card_url).netloc) \
                or card_url
        name = card.get("name") or agent_id
        entry = registry.register(agent_id, card_url, card=card, name=name)
        return ok({"agent": entry, "agents": registry.list()})
    except Exception as exc:  # noqa: BLE001
        return fail(502, f"拉取 AgentCard 失败：{exc}", "INTERNAL_ERROR")


async def handle_a2a_delete(request: Request, ctx=Depends(get_auth_ctx)):
    """DELETE /api/a2a?id= —— 移除一个生态伙伴。"""
    aid = request.query_params.get("id", "")
    if not aid:
        return fail(400, "缺少 id 参数", "INVALID_PARAM")
    ok_ = ctx.svc.A2ARegistry().unregister(aid)
    return ok({"ok": ok_, "agents": ctx.svc.A2ARegistry().list()})


async def handle_agent_card(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /.well-known/agent-card.json —— A2A AgentCard（base 取 Host 头）。"""
    host_hdr = request.headers.get("host") or f"{ctx.host}:{ctx.port}"
    err = ctx.ensure_agent()
    card = ctx.svc.build_agent_card(ctx.agent if not err else None,
                                    f"http://{host_hdr}")
    return ok(card)


async def handle_a2a_method_not_allowed(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /a2a —— JSON-RPC 端点只接受 POST。"""
    return fail(405, "Method Not Allowed", "METHOD_NOT_ALLOWED",
                details={"hint": "POST JSON-RPC to /a2a"})


async def handle_a2a_inbox_get(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/a2a/inbox —— 入站消息列表 + 未读数。"""
    try:
        from app.a2a_inbox import list_inbound, unread_count
        items = list_inbound()
        return ok({"items": items, "unread": unread_count(),
                   "count": len(items)})
    except Exception as exc:  # noqa: BLE001
        return fail(500, str(exc), "INTERNAL_ERROR")


async def handle_a2a_inbox_read(request: Request, iid: str,
                                ctx=Depends(get_auth_ctx)):
    """POST /api/a2a/inbox/<id>/read —— 标记已读。"""
    from app.a2a_inbox import mark_read
    return ok({"ok": mark_read(iid)})


async def handle_a2a_inbox_delete(request: Request, iid: str,
                                  ctx=Depends(get_auth_ctx)):
    """DELETE /api/a2a/inbox/<id> —— 删除一条入站消息。"""
    from app.a2a_inbox import delete_inbound
    return ok({"ok": delete_inbound(iid)})
