"""文件级快照 HTTP 路由：列出快照 / 还原快照。"""
from __future__ import annotations

import asyncio
import logging
from urllib.parse import parse_qs

from fastapi import Depends, Request
from fastapi.responses import JSONResponse

from app.infra.http_utils import get_auth_ctx
from app.bootstrap import AppContext

logger = logging.getLogger("synapse_agent.api_snapshots")


def _ok(data) -> JSONResponse:
    return JSONResponse({"ok": True, "data": data})


def _fail(message: str, error_code: str = "SNAPSHOT_ERROR") -> JSONResponse:
    return JSONResponse({"ok": False, "error": message, "error_code": error_code,
                         "message": message}, status_code=400)


async def handle_snapshots_list(request: Request,
                                ctx: AppContext = Depends(get_auth_ctx)):
    """GET /api/snapshots?thread_id= —— 列出文件快照（时间倒序）。"""
    q = parse_qs(request.url.query)
    thread_id = (q.get("thread_id") or [""])[0]
    from app.memory.file_snapshot import list_snapshots
    return _ok(await asyncio.to_thread(list_snapshots, thread_id))


async def handle_snapshot_restore(request: Request,
                                  ctx: AppContext = Depends(get_auth_ctx)):
    """POST /api/snapshots/restore {snapshot_id} —— 把指定快照还原到目标路径。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    snap_id = str((body or {}).get("snapshot_id", ""))
    if not snap_id:
        return _fail("缺少 snapshot_id")
    from app.memory.file_snapshot import restore_snapshot
    result = await asyncio.to_thread(restore_snapshot, snap_id)
    if not result.get("ok"):
        return _fail(result.get("error", "还原失败"))
    return _ok(result)
