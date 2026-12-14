# -*- coding: utf-8 -*-
"""会话历史 HTTP 接口（原生 FastAPI）。

GET    /api/sessions        -> {threads, deleted_ids}
POST   /api/sessions        -> 保存快照并返回 saved、stale 或 deleted
DELETE /api/sessions/<tid>  -> 删除并返回 restore_token，供撤销时提交
"""
from __future__ import annotations

from fastapi import Depends, Request

from app.memory.chat_history import delete_thread, list_session_history, save_thread
from app.infra.http_utils import body_json, fail, get_auth_ctx, ok


async def handle_sessions_list(request: Request, ctx=Depends(get_auth_ctx)):
    threads, deleted_ids = list_session_history()
    return ok({"threads": threads, "deleted_ids": deleted_ids})


async def handle_session_save(request: Request, ctx=Depends(get_auth_ctx)):
    body = await body_json(request)
    tid = body.get("id")
    if not tid:
        return fail(400, "missing id", "INVALID_PARAM")
    messages = body.get("messages", [])
    if not isinstance(messages, list):
        messages = []
    restore_token = body.get("restore_token")
    if restore_token is not None and not isinstance(restore_token, str):
        return fail(400, "restore_token 必须是字符串", "INVALID_PARAM")
    try:
        ts = int(body.get("ts") or 0)
    except (ValueError, TypeError, OverflowError):
        return fail(400, "ts 必须是整数", "INVALID_PARAM")
    result = save_thread(str(tid), str(body.get("title", "新会话")), ts, messages,
                         restore_token=restore_token)
    return ok({"ok": result["status"] == "saved", **result})


async def handle_session_delete(request: Request, name: str,
                                ctx=Depends(get_auth_ctx)):
    tid = name.strip("/")
    if not tid:
        return fail(400, "missing id", "INVALID_PARAM")
    restore_token = delete_thread(tid)
    return ok({"ok": True, "restore_token": restore_token})
