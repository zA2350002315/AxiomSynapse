"""多智能体协作 API 接口

提供 REST + WebSocket 接口：
- POST   /api/collab/sessions          创建协作会话
- GET    /api/collab/sessions          会话列表
- GET    /api/collab/sessions/{id}     会话详情
- DELETE /api/collab/sessions/{id}     删除会话
- POST   /api/collab/sessions/{id}/messages  发送用户消息
- POST   /api/collab/sessions/{id}/stop      停止协作
- WS     /api/collab/ws                 WebSocket实时推送
"""
import asyncio
import json
import logging
import time
import uuid
from typing import Optional, List, Dict, Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, HTTPException, Query
from pydantic import BaseModel, Field

from app.collaboration import engine, CollabMessage

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/collab", tags=["collaboration"])


# ============================================================================
# 请求/响应模型
# ============================================================================

class CreateSessionRequest(BaseModel):
    user_request: str = Field(..., description="用户原始请求")
    role_ids: Optional[List[str]] = Field(None, description="指定角色ID列表")
    title: Optional[str] = Field(None, description="会话标题")
    auto_start: bool = Field(True, description="是否自动开始协作")


class SendMessageRequest(BaseModel):
    content: str = Field(..., description="消息内容")
    mentions: Optional[List[str]] = Field(None, description="@提及的Agent ID列表")


class ApiResponse(BaseModel):
    ok: bool = True
    request_id: str = ""
    data: Optional[Any] = None
    error: Optional[str] = None
    error_code: Optional[str] = None


def _resp(data: Any = None, error: str = None, error_code: str = None) -> Dict:
    return {
        "ok": error is None,
        "request_id": uuid.uuid4().hex[:16],
        "data": data,
        "error": error,
        "error_code": error_code,
    }


# ============================================================================
# REST 接口
# ============================================================================

@router.post("/sessions")
async def create_session(req: CreateSessionRequest):
    """创建协作会话"""
    try:
        session = engine.create_session(
            user_request=req.user_request,
            role_ids=req.role_ids,
            title=req.title,
        )

        # 自动开始协作
        if req.auto_start:
            await engine.start_collaboration(session.session_id, req.role_ids)

        return _resp({
            "session_id": session.session_id,
            "title": session.title,
            "user_request": session.user_request,
            "status": session.status,
            "created_at": session.created_at,
            "agents": [a.to_dict() for a in session.list_agents()],
            "messages": [m.to_dict() for m in session.get_messages()],
            "tasks": [t.to_dict() for t in session.list_tasks()],
        })
    except Exception as e:
        logger.error(f"[collab] Create session failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=_resp(error=str(e), error_code="CREATE_FAILED"))


@router.get("/sessions")
async def list_sessions():
    """会话列表"""
    return _resp(engine.list_sessions())


@router.get("/sessions/{session_id}")
async def get_session(session_id: str):
    """会话详情"""
    session = engine.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail=_resp(error="Session not found", error_code="NOT_FOUND"))
    return _resp(session.to_dict())


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str):
    """删除会话"""
    session = engine.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail=_resp(error="Session not found", error_code="NOT_FOUND"))
    await engine.delete_session(session_id)
    return _resp({"session_id": session_id, "deleted": True})


@router.post("/sessions/{session_id}/messages")
async def send_message(session_id: str, req: SendMessageRequest):
    """发送用户消息到协作群"""
    session = engine.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail=_resp(error="Session not found", error_code="NOT_FOUND"))

    try:
        msg = await engine.send_user_message(session_id, req.content, req.mentions)
        return _resp(msg.to_dict())
    except Exception as e:
        logger.error(f"[collab] Send message failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=_resp(error=str(e), error_code="SEND_FAILED"))


@router.get("/sessions/{session_id}/messages")
async def get_messages(session_id: str, limit: Optional[int] = Query(None, description="返回消息数量限制")):
    """获取会话消息列表"""
    session = engine.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail=_resp(error="Session not found", error_code="NOT_FOUND"))
    messages = session.get_messages(limit)
    return _resp([m.to_dict() for m in messages])


@router.post("/sessions/{session_id}/stop")
async def stop_session(session_id: str):
    """停止协作"""
    session = engine.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail=_resp(error="Session not found", error_code="NOT_FOUND"))
    await engine.stop_collaboration(session_id)
    return _resp({"session_id": session_id, "stopped": True})


@router.post("/sessions/{session_id}/start")
async def start_session(session_id: str, role_ids: Optional[List[str]] = None):
    """开始/重新开始协作"""
    session = engine.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail=_resp(error="Session not found", error_code="NOT_FOUND"))
    await engine.start_collaboration(session_id, role_ids)
    return _resp({"session_id": session_id, "started": True})


@router.get("/stats")
async def get_stats():
    """获取协作引擎统计信息"""
    return _resp(engine.get_stats())


# ============================================================================
# P3: 协作历史
# ============================================================================

@router.get("/history")
async def list_history(limit: int = Query(20, description="返回数量")):
    """列出历史协作会话"""
    sessions = engine.list_history(limit)
    return _resp({"sessions": sessions, "total": len(sessions)})


@router.get("/history/{session_id}")
async def get_history_session(session_id: str):
    """获取历史协作会话详情"""
    data = engine.get_history_session(session_id)
    if not data:
        raise HTTPException(status_code=404, detail=_resp(error="History session not found", error_code="NOT_FOUND"))
    return _resp(data)


# ============================================================================
# P3: 协作结果导出
# ============================================================================

@router.get("/sessions/{session_id}/export")
async def export_session(session_id: str):
    """导出协作会话为 Markdown"""
    md = engine.export_session_markdown(session_id)
    if not md or md.startswith("# 会话不存在"):
        raise HTTPException(status_code=404, detail=_resp(error="Session not found", error_code="NOT_FOUND"))
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse(content=md, media_type="text/markdown; charset=utf-8")


# ============================================================================
# P3: 人类介入点
# ============================================================================

class ApprovalRequest(BaseModel):
    approved: bool = Field(..., description="是否同意")
    comment: Optional[str] = Field(None, description="补充说明")


@router.post("/sessions/{session_id}/approve")
async def submit_approval(session_id: str, req: ApprovalRequest):
    """人类提交确认结果"""
    if not engine.is_waiting_approval(session_id):
        raise HTTPException(status_code=400, detail=_resp(error="Session is not waiting for approval", error_code="NOT_WAITING"))
    success = engine.submit_approval(session_id, req.approved, req.comment or "")
    if not success:
        raise HTTPException(status_code=500, detail=_resp(error="Failed to submit approval", error_code="INTERNAL_ERROR"))
    return _resp({"session_id": session_id, "approved": req.approved, "submitted": True})


@router.get("/sessions/{session_id}/approval")
async def get_approval_status(session_id: str):
    """获取会话是否在等待人类确认"""
    waiting = engine.is_waiting_approval(session_id)
    pending = engine.pending_approval.get(session_id) if waiting else None
    return _resp({"waiting": waiting, "pending": pending})


# ============================================================================
# WebSocket 接口
# ============================================================================

@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, session_id: str = Query(..., description="协作会话ID")):
    """WebSocket 实时推送

    客户端消息格式::
        {"type": "user_message", "content": "...", "mentions": ["agent_id"]}
        {"type": "stop"}
        {"type": "ping"}

    服务端推送格式::
        {"type": "message", "data": {CollabMessage}, "ts": ...}
        {"type": "agent_state", "data": {agent_dict}, "ts": ...}
        {"type": "task_update", "data": {task_dict}, "ts": ...}
        {"type": "session_snapshot", "data": {session_dict}, "ts": ...}
        {"type": "connected", "data": {session_id, conn_id}, "ts": ...}
        {"type": "pong"}
    """
    # 验证会话存在
    session = engine.get_session(session_id)
    if not session:
        await websocket.close(code=4004, reason="Session not found")
        return

    await websocket.accept()
    conn_id = uuid.uuid4().hex[:12]

    try:
        # 注册连接
        await engine.connect_ws(session_id, conn_id, websocket)
        logger.info(f"[collab] WS connected: session={session_id}, conn={conn_id}")

        # 消息循环
        while True:
            try:
                data = await websocket.receive_text()
            except WebSocketDisconnect:
                break

            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                await websocket.send_json({
                    "type": "error",
                    "error": "Invalid JSON",
                    "ts": time.time(),
                })
                continue

            msg_type = message.get("type", "")

            if msg_type == "ping":
                await websocket.send_json({"type": "pong", "ts": time.time()})

            elif msg_type == "user_message":
                content = message.get("content", "")
                mentions = message.get("mentions", [])
                if content:
                    await engine.send_user_message(session_id, content, mentions)

            elif msg_type == "stop":
                await engine.stop_collaboration(session_id)

            elif msg_type == "start":
                role_ids = message.get("role_ids")
                await engine.start_collaboration(session_id, role_ids)

            else:
                logger.debug(f"[collab] Unknown WS message type: {msg_type}")

    except WebSocketDisconnect:
        logger.info(f"[collab] WS disconnected: session={session_id}, conn={conn_id}")
    except Exception as e:
        logger.error(f"[collab] WS error: {e}", exc_info=True)
    finally:
        await engine.disconnect_ws(session_id, conn_id)
        logger.info(f"[collab] WS cleaned up: session={session_id}, conn={conn_id}")
