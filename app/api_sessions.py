# -*- coding: utf-8 -*-
"""会话历史 HTTP 接口（原生 FastAPI）。

GET    /api/sessions        -> {"threads": {tid: {title, ts, messages}}}
POST   /api/sessions        -> body {id, title, ts, messages} 落盘（upsert）
DELETE /api/sessions/<tid>  -> 删除
"""
from __future__ import annotations

from fastapi import Depends, Request

from app.chat_history import delete_thread, list_threads, save_thread
from app.http_utils import body_json, fail, get_auth_ctx, ok


async def handle_sessions_list(request: Request, ctx=Depends(get_auth_ctx)):
    return ok({"threads": list_threads()})


async def handle_session_save(request: Request, ctx=Depends(get_auth_ctx)):
    body = await body_json(request)
    tid = body.get("id")
    if not tid:
        return fail(400, "missing id", "INVALID_PARAM")
    messages = body.get("messages", [])
    if not isinstance(messages, list):
        messages = []
    save_thread(str(tid), str(body.get("title", "新会话")),
                int(body.get("ts") or 0), messages)
    return ok({"ok": True})


async def handle_session_delete(request: Request, name: str,
                                ctx=Depends(get_auth_ctx)):
    tid = name.strip("/")
    if not tid:
        return fail(400, "missing id", "INVALID_PARAM")
    delete_thread(tid)
    return ok({"ok": True})
