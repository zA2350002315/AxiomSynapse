"""
完整体多智能体协作 v2 - API 接口
"""

import asyncio
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from app.http_utils import get_auth_ctx, authenticate_websocket
from app.security.context import execution_owner, execution_role
from app.safe_paths import child_path
from pydantic import BaseModel, Field

from .session import CollaborationSession
from .types import SessionConfig, SessionStatus

# 项目根目录（app/collaboration_v2/api.py -> parents[2] = 项目根）
from app.app_paths import WRITABLE_DIR as _COLLAB_ROOT
_COLLAB_HISTORY_DIR = _COLLAB_ROOT / "data" / "collab_v2"

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/collab/v2", tags=["collaboration-v2"])

# 全局会话管理器
_sessions: Dict[str, CollaborationSession] = {}
_ws_connections: Dict[str, List[WebSocket]] = {}


# ============================================================================
# 请求/响应模型
# ============================================================================

class CreateSessionRequest(BaseModel):
    user_request: str
    roles: Optional[List[str]] = None
    config: Optional[Dict[str, Any]] = None


class SendMessageRequest(BaseModel):
    content: str
    mentions: Optional[List[str]] = None
    client_message_id: Optional[str] = Field(default=None, min_length=1, max_length=128)


class ApprovalRequest(BaseModel):
    agent_id: str
    decision: str


class AcceptSessionRequest(BaseModel):
    artifacts: Dict[str, str] = Field(default_factory=dict)
    message_id: Optional[str] = Field(default=None, min_length=1, max_length=128)


class ApiResponse(BaseModel):
    ok: bool = True
    request_id: str = ""
    data: Any = None
    error: Optional[str] = None
    error_code: Optional[str] = None


# ============================================================================
# 辅助函数
# ============================================================================

def _make_response(data: Any = None) -> Dict[str, Any]:
    return {
        "ok": True,
        "request_id": uuid.uuid4().hex[:12],
        "data": data,
    }


def _make_error(error: str, error_code: str = "ERROR") -> Dict[str, Any]:
    return {
        "ok": False,
        "request_id": uuid.uuid4().hex[:12],
        "error": error,
        "error_code": error_code,
    }


def _get_session(session_id: str) -> CollaborationSession:
    if session_id not in _sessions:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    session = _sessions[session_id]
    if execution_role.get() != "admin" and getattr(session, "owner_id", "local") != execution_owner.get():
        raise HTTPException(403, "无权访问该会话")
    return session


async def _broadcast_to_ws(session_id: str, event_type: str, data: Any) -> None:
    """广播事件到 WebSocket 连接"""
    if session_id not in _ws_connections:
        return

    message = {
        "type": event_type,
        "data": data,
        "timestamp": time.time(),
    }

    disconnected = []
    # 使用列表副本，避免遍历时被其他协程修改
    for ws in list(_ws_connections.get(session_id, [])):
        try:
            await ws.send_json(message)
        except Exception as e:
            logger.debug(f"[collab-v2] broadcast send failed: {e}")
            disconnected.append(ws)

    for ws in disconnected:
        if session_id in _ws_connections and ws in _ws_connections[session_id]:
            _ws_connections[session_id].remove(ws)


def _bind_session(session: CollaborationSession) -> None:
    session.on_message = lambda msg: _broadcast_to_ws(session.session_id, "message", msg.to_dict())
    session.on_agent_state = lambda agent_id, state, action: _broadcast_to_ws(
        session.session_id, "agent_state", {"agent_id": agent_id, "state": state.value, "action": action})
    session.on_tool_call_start = lambda agent_id, tool_name, tool_args, call_id: _broadcast_to_ws(
        session.session_id, "tool_call_start", {"agent_id": agent_id, "tool_name": tool_name, "tool_args": tool_args, "tool_call_id": call_id})
    session.on_tool_call_end = lambda agent_id, tool_name, result, success, call_id: _broadcast_to_ws(
        session.session_id, "tool_call_end", {"agent_id": agent_id, "tool_name": tool_name, "result": str(result)[:500], "success": success, "tool_call_id": call_id})
    session.on_session_state = lambda state: _broadcast_to_ws(session.session_id, "session_state", state)


# ============================================================================
# REST 接口
# ============================================================================

@router.post("/sessions")
async def create_session(req: CreateSessionRequest, ctx=Depends(get_auth_ctx)):
    """创建协作会话"""
    try:
        config = SessionConfig(**(req.config or {}))
        session = CollaborationSession(
            config=config,
            roles=req.roles,
        )

        session.owner_id = ctx.user_id

        _bind_session(session)

        _sessions[session.session_id] = session

        # 启动会话
        await session.start(req.user_request)

        return _make_response({
            "session_id": session.session_id,
            "status": session.status.value,
            "agents": session.get_agents(),
        })

    except Exception as e:
        logger.error(f"[collab-v2] Create session error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sessions")
async def list_sessions(ctx=Depends(get_auth_ctx)):
    """列出所有会话"""
    sessions = []
    for session_id, session in _sessions.items():
        if ctx.user_role != "admin" and getattr(session, "owner_id", "local") != ctx.user_id:
            continue
        sessions.append({
            "session_id": session_id,
            "status": session.status.value,
            "user_request": session.user_request,
            "created_at": session.created_at,
            "message_count": session.message_bus.get_message_count(),
            "agent_count": len(session.agents),
        })
    return _make_response(sessions)


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, ctx=Depends(get_auth_ctx)):
    """获取会话详情"""
    session = _get_session(session_id)
    await session.refresh_acceptance()
    return _make_response(session.get_status())


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, ctx=Depends(get_auth_ctx)):
    """删除会话：清理内存会话 + 磁盘历史文件"""
    if session_id in _sessions:
        session = _get_session(session_id)
        await session.stop()
        del _sessions[session_id]
    hist_file = child_path(_COLLAB_HISTORY_DIR, f"{session_id}.json")
    if hist_file.exists():
        data = json.loads(hist_file.read_text(encoding="utf-8"))
        if ctx.user_role != "admin" and data.get("owner_id", "local") != ctx.user_id:
            raise HTTPException(403, "无权访问该会话")
        hist_file.unlink()
    return _make_response({"deleted": True})


@router.post("/sessions/{session_id}/stop")
async def stop_session(session_id: str, ctx=Depends(get_auth_ctx)):
    """停止会话"""
    session = _get_session(session_id)
    await session.stop()
    return _make_response(session.get_status())


@router.post("/sessions/{session_id}/pause")
async def pause_session(session_id: str, ctx=Depends(get_auth_ctx)):
    """暂停会话"""
    session = _get_session(session_id)
    await session.pause()
    return _make_response(session.get_status())


@router.post("/sessions/{session_id}/resume")
async def resume_session(session_id: str, ctx=Depends(get_auth_ctx)):
    """恢复会话"""
    session = _get_session(session_id)
    try:
        await session.resume()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _make_response(session.get_status())


@router.post("/sessions/{session_id}/approval")
async def resolve_approval(session_id: str, req: ApprovalRequest, ctx=Depends(get_auth_ctx)):
    session = _get_session(session_id)
    try:
        await session.resolve_approval(req.agent_id, req.decision)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _make_response(session.get_status())


@router.post("/sessions/{session_id}/interrupt")
async def interrupt_session(session_id: str, ctx=Depends(get_auth_ctx)):
    """打断当前发言者"""
    session = _get_session(session_id)
    await session.interrupt()
    return _make_response({"interrupted": True})


@router.post("/sessions/{session_id}/messages")
async def send_message(session_id: str, req: SendMessageRequest, ctx=Depends(get_auth_ctx)):
    """发送用户消息"""
    session = _get_session(session_id)
    try:
        message = await session.send_user_message(req.content, req.mentions, req.client_message_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _make_response(message.to_dict())


@router.get("/sessions/{session_id}/messages")
async def get_messages(session_id: str, limit: int = 50, offset: int = 0, ctx=Depends(get_auth_ctx)):
    """获取消息列表"""
    session = _get_session(session_id)
    messages = await asyncio.to_thread(session.get_messages, limit=limit, offset=offset)
    return _make_response({
        "messages": messages,
        "total": session.message_bus.get_message_count(),
    })


@router.get("/sessions/{session_id}/agents")
async def get_agents(session_id: str, ctx=Depends(get_auth_ctx)):
    """获取 Agent 列表"""
    session = _get_session(session_id)
    return _make_response(session.get_agents())


@router.get("/sessions/{session_id}/agents/{agent_id}")
async def get_agent(session_id: str, agent_id: str, ctx=Depends(get_auth_ctx)):
    """获取 Agent 详情"""
    session = _get_session(session_id)
    if agent_id not in session.agents:
        raise HTTPException(status_code=404, detail=f"Agent not found: {agent_id}")
    agent = session.agents[agent_id]
    return _make_response(agent.to_dict())


async def _session_artifacts(session: CollaborationSession) -> List[Dict[str, Any]]:
    from app.bootstrap import ensure_agent, await_engine
    await asyncio.to_thread(ensure_agent)
    from app.bootstrap import AGENT
    async def collect():
        return [await AGENT.program_session(agent.thread_id) for agent in session.agents.values()]
    views = await await_engine(collect())
    artifacts = {}
    for agent, view in zip(session.agents.values(), views):
        for artifact in view.get("artifacts", []):
            item = artifacts.setdefault(artifact["path"], {**artifact, "sources": []})
            if agent.name not in item["sources"]:
                item["sources"].append(agent.name)
    return list(artifacts.values())


@router.get("/sessions/{session_id}/artifacts")
async def get_session_artifacts(session_id: str, ctx=Depends(get_auth_ctx)):
    session = _get_session(session_id)
    return _make_response(await _session_artifacts(session))


@router.get("/sessions/{session_id}/artifact")
async def inspect_session_artifact(session_id: str, path: str, ctx=Depends(get_auth_ctx)):
    from app.program.lifecycle import file_digest, workspace_file
    from app.sandbox import _workdir
    session = _get_session(session_id)
    if path not in {item["path"] for item in await _session_artifacts(session)}:
        raise HTTPException(404, "未找到本会话产物")
    try:
        file = workspace_file(path, _workdir())
        def read_preview():
            with file.open("rb") as stream:
                return stream.read(128 * 1024 + 1)
        before = await asyncio.to_thread(file_digest, file)
        data = await asyncio.to_thread(read_preview)
        digest = await asyncio.to_thread(file_digest, file)
        if before != digest:
            raise ValueError("文件读取期间发生变化，请重新检查")
        try:
            content, binary = data[:128 * 1024].decode("utf-8"), False
        except UnicodeDecodeError:
            content, binary = "", True
        return _make_response({"path": str(file), "sha256": digest, "content": content,
                               "binary": binary, "truncated": len(data) > 128 * 1024})
    except (OSError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/sessions/{session_id}/acceptance")
async def accept_session(session_id: str, req: AcceptSessionRequest, ctx=Depends(get_auth_ctx)):
    from app.program.lifecycle import file_digest, workspace_file
    from app.sandbox import _workdir
    session = _get_session(session_id)
    if session.status != SessionStatus.COMPLETED or not (req.artifacts or req.message_id):
        raise HTTPException(400, "讨论结束后，请先检查产物或回复")
    message = await asyncio.to_thread(session.get_message_by_id, req.message_id) if req.message_id else None
    if req.message_id and (not message or message.sender_type != "agent" or message.msg_type != "text" or not message.content.strip() or message.content.lstrip().startswith("[出错]")):
        raise HTTPException(400, "无法确认该回复")
    available = {item["path"] for item in await _session_artifacts(session)} if req.artifacts else set()
    try:
        for path, expected in req.artifacts.items():
            if path not in available or await asyncio.to_thread(file_digest, workspace_file(path, _workdir())) != expected:
                raise ValueError("产物已变化或不属于本次协作，请重新检查")
    except (OSError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    previous = session.task_acceptance
    session.task_acceptance = {"status": "user_confirmed", "artifacts": req.artifacts, "message_id": req.message_id}
    try:
        await session._save_snapshot()
    except Exception:
        session.task_acceptance = previous
        raise
    await session._push_session_state()
    return _make_response(session.get_status())


@router.get("/history")
async def list_history(ctx=Depends(get_auth_ctx)):
    """列出历史会话"""
    if not _COLLAB_HISTORY_DIR.exists():
        return _make_response([])

    history = []
    for filepath in sorted(_COLLAB_HISTORY_DIR.glob("*.json"), reverse=True):
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if ctx.user_role != "admin" and data.get("owner_id", "local") != ctx.user_id:
                    continue
                history.append({
                    "session_id": data.get("session_id"),
                    "user_request": data.get("user_request"),
                    "status": data.get("status"),
                    "created_at": data.get("created_at"),
                    "completed_at": data.get("completed_at"),
                    "message_count": data.get("message_count"),
                })
            except Exception as e:
                logger.error(f"[collab-v2] Read history error: {e}")

    history.sort(key=lambda item: item.get("created_at") or 0, reverse=True)
    return _make_response(history[:50])


@router.get("/history/{session_id}")
async def get_history(session_id: str, ctx=Depends(get_auth_ctx)):
    """获取历史会话详情"""
    filepath = child_path(_COLLAB_HISTORY_DIR, f"{session_id}.json")
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="History not found")

    with open(filepath, "r", encoding="utf-8") as f:
        data = json.load(f)
    if ctx.user_role != "admin" and data.get("owner_id", "local") != ctx.user_id:
        raise HTTPException(403, "无权访问该会话")
    return _make_response(data)


@router.post("/history/{session_id}/restore")
async def restore_history(session_id: str, ctx=Depends(get_auth_ctx)):
    filepath = child_path(_COLLAB_HISTORY_DIR, f"{session_id}.json")
    if not filepath.exists():
        raise HTTPException(404, "History not found")
    data = json.loads(filepath.read_text(encoding="utf-8"))
    if ctx.user_role != "admin" and data.get("owner_id", "local") != ctx.user_id:
        raise HTTPException(403, "无权访问该会话")
    if session_id in _sessions:
        raise HTTPException(409, "会话仍在运行，请返回现有会话")
    if data.get("status") not in {status.value for status in SessionStatus}:
        raise HTTPException(400, "会话状态无效，无法打开历史")
    session = CollaborationSession.from_snapshot(data)
    _bind_session(session)
    _sessions[session_id] = session
    return _make_response(session.get_status())


# ============================================================================
# WebSocket 接口
# ============================================================================

@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    """WebSocket 实时消息流"""
    try:
        await authenticate_websocket(websocket)
        session = _get_session(session_id)
    except (HTTPException, ValueError):
        await websocket.close(code=1008)
        return
    await websocket.accept()

    # 注册连接
    if session_id not in _ws_connections:
        _ws_connections[session_id] = []
    _ws_connections[session_id].append(websocket)

    logger.info(f"[collab-v2] WebSocket connected: {session_id}")

    try:
        # 发送连接成功消息
        await websocket.send_json({
            "type": "connected",
            "data": {"session_id": session_id},
        })

        # 发送当前会话状态
        session = _sessions[session_id]
        await session.refresh_acceptance()
        await websocket.send_json({
            "type": "session_state",
            "data": session.get_status(),
        })

        # 发送历史消息
        async with session._history_lock:
            messages = await asyncio.to_thread(session.get_messages, limit=None)
            await websocket.send_json({
                "type": "message_history",
                "data": {"messages": messages},
            })

        # 监听客户端消息
        while True:
            data = await websocket.receive_json()
            event_type = data.get("type", "")

            if event_type == "user_message":
                content = data.get("content", "")
                mentions = data.get("mentions", [])
                if content:
                    await session.send_user_message(content, mentions)

            elif event_type == "stop":
                await session.stop()

            elif event_type == "pause":
                await session.pause()

            elif event_type == "resume":
                await session.resume()

            elif event_type == "interrupt":
                await session.interrupt()

            elif event_type == "ping":
                await websocket.send_json({"type": "pong", "data": {"timestamp": time.time()}})

    except WebSocketDisconnect:
        logger.info(f"[collab-v2] WebSocket disconnected: {session_id}")
    except Exception as e:
        logger.error(f"[collab-v2] WebSocket error: {e}")
    finally:
        # 移除连接
        if session_id in _ws_connections:
            if websocket in _ws_connections[session_id]:
                _ws_connections[session_id].remove(websocket)
