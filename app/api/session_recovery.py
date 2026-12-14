"""会话异常恢复 HTTP API（任务5）。

- ``GET  /api/sessions/interrupted``           列出所有 interrupted 状态的会话
- ``POST /api/sessions/{tid}/recover``          恢复指定会话（从检查点继续）
- ``POST /api/sessions/{tid}/discard``          放弃恢复，清理检查点

恢复语义：
- 完整会话状态（消息/scratchpad/plan）已由 SQLiteCheckpointSaver 持久化；
- 恢复时把检查点状态从 ``interrupted`` 改为 ``recovered``，前端下次发消息即从
  ``restore_session`` 加载该状态继续；
- 有未完成副作用（文件写入等）的会话，返回 ``needs_confirmation=true``，
  前端提示用户确认后再重放。
"""
from __future__ import annotations

import logging
from fastapi import Depends, Request

from app.infra.http_utils import body_json, fail, get_auth_ctx, ok
from app.memory import session_checkpoint as _sc

logger = logging.getLogger("synapse_agent.api_session_recovery")


def _can_access(ctx, metadata):
    return (getattr(ctx, "user_role", None) == "admin"
            or metadata.get("owner_id", "local") == getattr(ctx, "user_id", None))


def _is_running(ctx, thread_id):
    task = getattr(ctx, "running", {}).get(thread_id)
    lock = getattr(getattr(ctx, "agent", None), "_thread_locks", {}).get(thread_id)
    return ((task is not None and not task.done()) or (lock is not None and lock.locked())
            or _sc.is_session_active(thread_id))


async def handle_list_interrupted(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/sessions/interrupted —— 列出所有未完成会话。"""
    try:
        sessions = _sc.list_interrupted_sessions()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[recovery] 列出检查点失败: %s", exc)
        return fail(503, "检查点读取失败，请重试", "RECOVERY_LOAD_FAILED")
    sessions = [cp for cp in sessions if _can_access(ctx, cp.get("metadata") or {})]
    return ok({"sessions": sessions, "total": len(sessions)})


async def handle_recover_session(request: Request, name: str,
                                  ctx=Depends(get_auth_ctx)):
    """POST /api/sessions/{tid}/recover —— 恢复指定会话。

    返回 ``{ok, data: {thread_id, status, needs_confirmation, last_tool_call_id}}``。
    前端拿到后可直接加载该会话的消息历史继续对话。
    """
    tid = name.strip("/")
    if not tid:
        return fail(400, "missing session id", "INVALID_PARAM")
    if _is_running(ctx, tid):
        return fail(409, "会话仍在执行，请先停止后再恢复", "THREAD_BUSY")

    try:
        cp = _sc.get_store().get(tid)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[recovery] 读取检查点失败 thread=%s: %s", tid[-8:], exc)
        return fail(503, "检查点读取失败，请重试", "RECOVERY_LOAD_FAILED")
    if cp is None:
        return fail(404, f"会话 {tid} 无检查点记录", "NOT_FOUND")
    if not _can_access(ctx, cp.metadata):
        return fail(403, "无权访问该会话", "FORBIDDEN")

    if cp.status not in (_sc.SessionStatus.INTERRUPTED, _sc.SessionStatus.RUNNING):
        return fail(409, f"会话 {tid} 状态为 {cp.status}，无需恢复", "INVALID_STATE")

    # 标记为 recovered（完整状态由 SQLiteCheckpointSaver 持久化，前端加载即可）
    try:
        if not _sc.get_store().mark_recovered(cp):
            return fail(409, "会话状态已经变化，请刷新后重试", "STATE_CHANGED")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[recovery] 恢复标记失败 thread=%s: %s", tid[-8:], exc)
        return fail(503, "恢复状态保存失败，请重试", "RECOVERY_SAVE_FAILED")

    return ok({
        "thread_id": tid,
        "status": "recovered",
        "needs_confirmation": cp.has_pending_effects,
        "last_tool_call_id": cp.last_tool_call_id,
        "summary": cp.summary,
        "message_count": cp.message_count,
    })


async def handle_discard_session(request: Request, name: str,
                                  ctx=Depends(get_auth_ctx)):
    """POST /api/sessions/{tid}/discard —— 放弃恢复，清理检查点。"""
    tid = name.strip("/")
    if not tid:
        return fail(400, "missing session id", "INVALID_PARAM")
    if _is_running(ctx, tid):
        return fail(409, "会话仍在执行，请先停止后再放弃恢复", "THREAD_BUSY")

    try:
        cp = _sc.get_store().get(tid)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[recovery] 读取检查点失败 thread=%s: %s", tid[-8:], exc)
        return fail(503, "检查点读取失败，请重试", "RECOVERY_LOAD_FAILED")
    if cp is None:
        return fail(404, f"会话 {tid} 无检查点记录", "NOT_FOUND")
    if not _can_access(ctx, cp.metadata):
        return fail(403, "无权访问该会话", "FORBIDDEN")
    try:
        if not _sc.get_store().delete(tid, expected=cp):
            return fail(409, "会话状态已经变化，请刷新后重试", "STATE_CHANGED")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[recovery] 放弃恢复失败 thread=%s: %s", tid[-8:], exc)
        return fail(503, "检查点删除失败，请重试", "RECOVERY_SAVE_FAILED")

    return ok({"thread_id": tid, "discarded": True})
