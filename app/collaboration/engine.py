"""多智能体协作 - 协作引擎核心"""
import asyncio
import json
import os
import logging
import time
import uuid
from typing import Dict, List, Optional, Callable, Any, Set

from .types import CollabMessage, CollabTask, AgentInstance, AgentState
from .shared_context import SharedContext
from .agent_pool import AgentPool
from .message_router import MessageRouter
from .leader import LeaderOrchestrator

logger = logging.getLogger(__name__)


class CollaborationEngine:
    """协作引擎核心

    负责：
    - 会话管理（创建/销毁/查询/列表）
    - 消息分发（实时推送到WebSocket客户端）
    - Agent池管理
    - Leader编排
    - 生命周期管理
    """

    def __init__(self):
        self.sessions: Dict[str, SharedContext] = {}
        self.agent_pools: Dict[str, AgentPool] = {}
        self.message_routers: Dict[str, MessageRouter] = {}
        self.leaders: Dict[str, LeaderOrchestrator] = {}
        self.running_tasks: Dict[str, asyncio.Task] = {}  # session_id -> running task

        # WebSocket连接管理
        self.ws_connections: Dict[str, Set[str]] = {}  # session_id -> set of conn_id
        self.ws_sockets: Dict[str, Any] = {}  # conn_id -> websocket

        # 回调
        self._on_message_callbacks: Dict[str, Callable] = {}  # session_id -> callback

        # P3: 持久化
        self.history_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "collab_history")
        os.makedirs(self.history_dir, exist_ok=True)

        # P3: 等待人类确认的会话
        self.pending_approval: Dict[str, Dict] = {}  # session_id -> {question, task_id, timeout}

    # ========================================================================
    # 会话管理
    # ========================================================================

    def create_session(self, user_request: str,
                       role_ids: Optional[List[str]] = None,
                       title: str = "") -> SharedContext:
        """创建协作会话

        Args:
            user_request: 用户原始请求
            role_ids: 指定要创建的角色ID列表（可选）
            title: 会话标题（可选，默认用用户请求前50字）

        Returns:
            SharedContext 会话上下文
        """
        session_id = uuid.uuid4().hex[:12]
        context = SharedContext(session_id, user_request, title)
        self.sessions[session_id] = context

        # 创建Agent池
        agent_pool = AgentPool(context)
        self.agent_pools[session_id] = agent_pool

        # 创建消息路由器
        message_router = MessageRouter(context, agent_pool)
        self.message_routers[session_id] = message_router

        # 创建Leader编排器
        leader = LeaderOrchestrator(context, agent_pool, message_router)
        self.leaders[session_id] = leader

        # 设置回调
        agent_pool.set_state_change_callback(
            lambda agent_dict: self._broadcast_agent_state(session_id, agent_dict)
        )
        message_router.set_message_callback(
            lambda msg: self._broadcast_message(session_id, msg)
        )
        leader.set_task_update_callback(
            lambda task: self._broadcast_task_update(session_id, task)
        )

        logger.info(f"[collab] Session created: {session_id}")
        return context

    def get_session(self, session_id: str) -> Optional[SharedContext]:
        return self.sessions.get(session_id)

    def list_sessions(self) -> List[Dict[str, Any]]:
        """列出所有会话（简要信息）"""
        return [
            {
                "session_id": ctx.session_id,
                "title": ctx.title,
                "user_request": ctx.user_request,
                "status": ctx.status,
                "created_at": ctx.created_at,
                "completed_at": ctx.completed_at,
                "agent_count": len(ctx.agents),
                "message_count": len(ctx.messages),
                "task_count": len(ctx.tasks),
            }
            for ctx in self.sessions.values()
        ]

    async def delete_session(self, session_id: str):
        """删除会话"""
        # 取消正在运行的任务
        task = self.running_tasks.pop(session_id, None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        # 销毁所有Agent
        agent_pool = self.agent_pools.pop(session_id, None)
        if agent_pool:
            await agent_pool.destroy_all()

        # 清理
        self.sessions.pop(session_id, None)
        self.message_routers.pop(session_id, None)
        self.leaders.pop(session_id, None)

        # 关闭WebSocket连接
        conns = self.ws_connections.pop(session_id, set())
        for conn_id in conns:
            ws = self.ws_sockets.pop(conn_id, None)
            if ws:
                try:
                    await ws.close()
                except Exception:
                    pass

        logger.info(f"[collab] Session deleted: {session_id}")

    # ========================================================================
    # 协作流程
    # ========================================================================

    async def start_collaboration(self, session_id: str,
                                   role_ids: Optional[List[str]] = None) -> str:
        """开始协作流程

        异步运行，不阻塞。结果通过WebSocket实时推送。
        """
        context = self.get_session(session_id)
        if not context:
            raise ValueError(f"Session not found: {session_id}")

        leader = self.leaders.get(session_id)
        if not leader:
            raise RuntimeError(f"Leader not found for session: {session_id}")

        # 如果已经在运行，先取消
        old_task = self.running_tasks.pop(session_id, None)
        if old_task:
            old_task.cancel()

        # 后台运行协作流程
        async def _run():
            try:
                result = await leader.run(context.user_request, role_ids)
                return result
            except asyncio.CancelledError:
                logger.info(f"[collab] Session {session_id} cancelled")
                context.stop()
            except Exception as e:
                logger.error(f"[collab] Session {session_id} failed: {e}", exc_info=True)
                context.fail(str(e))
                # 发送错误消息
                error_msg = CollabMessage(
                    sender_type="system",
                    sender_id="system",
                    sender_name="系统",
                    sender_avatar="❌",
                    sender_color="#e24b4a",
                    content=f"❌ 协作失败：{e}",
                    msg_type="system",
                )
                context.add_message(error_msg)
                self._broadcast_message(session_id, error_msg)

        task = asyncio.create_task(_run())
        self.running_tasks[session_id] = task
        return session_id

    async def stop_collaboration(self, session_id: str):
        """停止协作流程"""
        task = self.running_tasks.pop(session_id, None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        context = self.get_session(session_id)
        if context:
            context.stop()

        logger.info(f"[collab] Session {session_id} stopped")

    # ========================================================================
    # 消息处理
    # ========================================================================

    async def send_user_message(self, session_id: str, content: str,
                                 mentions: Optional[List[str]] = None) -> CollabMessage:
        """用户发送消息到协作群"""
        message_router = self.message_routers.get(session_id)
        if not message_router:
            raise ValueError(f"Session not found: {session_id}")

        msg = await message_router.process_user_message(content, mentions)
        return msg

    def get_messages(self, session_id: str,
                     limit: Optional[int] = None) -> List[CollabMessage]:
        """获取会话消息列表"""
        context = self.get_session(session_id)
        if not context:
            return []
        return context.get_messages(limit)

    # ========================================================================
    # WebSocket 连接管理
    # ========================================================================

    async def connect_ws(self, session_id: str, conn_id: str, websocket: Any):
        """注册WebSocket连接"""
        self.ws_sockets[conn_id] = websocket
        if session_id not in self.ws_connections:
            self.ws_connections[session_id] = set()
        self.ws_connections[session_id].add(conn_id)

        # 发送连接确认
        await self._send_to_conn(conn_id, {
            "type": "connected",
            "data": {"session_id": session_id, "conn_id": conn_id},
            "ts": time.time(),
        })

        # 发送当前状态快照
        context = self.get_session(session_id)
        if context:
            await self._send_to_conn(conn_id, {
                "type": "session_snapshot",
                "data": context.to_dict(),
                "ts": time.time(),
            })

    async def disconnect_ws(self, session_id: str, conn_id: str):
        """注销WebSocket连接"""
        self.ws_sockets.pop(conn_id, None)
        conns = self.ws_connections.get(session_id)
        if conns:
            conns.discard(conn_id)
            if not conns:
                self.ws_connections.pop(session_id, None)

    async def _send_to_conn(self, conn_id: str, message: Dict):
        """发送消息到指定连接"""
        ws = self.ws_sockets.get(conn_id)
        if not ws:
            return
        try:
            await ws.send_json(message)
        except Exception as e:
            logger.debug(f"[collab] WS send failed for {conn_id}: {e}")
            # 连接可能已断开，清理
            self.ws_sockets.pop(conn_id, None)

    async def _broadcast_to_session(self, session_id: str, message: Dict):
        """广播消息到会话的所有WebSocket连接"""
        conns = self.ws_connections.get(session_id, set())
        for conn_id in list(conns):
            await self._send_to_conn(conn_id, message)

    # ========================================================================
    # 事件广播
    # ========================================================================

    def _broadcast_message(self, session_id: str, message: CollabMessage):
        """广播新消息"""
        asyncio.create_task(self._broadcast_to_session(session_id, {
            "type": "message",
            "data": message.to_dict(),
            "ts": time.time(),
        }))

    def _broadcast_agent_state(self, session_id: str, agent_dict: Dict):
        """广播Agent状态变化"""
        asyncio.create_task(self._broadcast_to_session(session_id, {
            "type": "agent_state",
            "data": agent_dict,
            "ts": time.time(),
        }))

    def _broadcast_task_update(self, session_id: str, task: CollabTask):
        """广播任务状态更新"""
        asyncio.create_task(self._broadcast_to_session(session_id, {
            "type": "task_update",
            "data": task.to_dict(),
            "ts": time.time(),
        }))

    # ========================================================================
    # 统计
    # ========================================================================

    def get_stats(self) -> Dict[str, Any]:
        """获取引擎统计信息"""
        return {
            "total_sessions": len(self.sessions),
            "running_sessions": len([s for s in self.sessions.values() if s.status == "running"]),
            "completed_sessions": len([s for s in self.sessions.values() if s.status == "completed"]),
            "total_agents": sum(len(ctx.agents) for ctx in self.sessions.values()),
            "total_messages": sum(len(ctx.messages) for ctx in self.sessions.values()),
            "total_tasks": sum(len(ctx.tasks) for ctx in self.sessions.values()),
            "ws_connections": len(self.ws_sockets),
        }

    # ========================================================================
    # P3: 协作历史持久化
    # ========================================================================

    def save_session_to_history(self, session_id: str):
        """保存会话到历史文件"""
        ctx = self.sessions.get(session_id)
        if not ctx:
            return
        try:
            data = ctx.to_dict()
            filepath = os.path.join(self.history_dir, f"{session_id}.json")
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            logger.info(f"[collab] Session {session_id} saved to history")
        except Exception as e:
            logger.error(f"[collab] Failed to save session {session_id}: {e}")

    def list_history(self, limit: int = 20) -> List[Dict]:
        """列出历史会话（按时间倒序）"""
        sessions = []
        try:
            files = [f for f in os.listdir(self.history_dir) if f.endswith(".json")]
            files.sort(key=lambda f: os.path.getmtime(os.path.join(self.history_dir, f)), reverse=True)
            for f in files[:limit]:
                filepath = os.path.join(self.history_dir, f)
                try:
                    with open(filepath, "r", encoding="utf-8") as fp:
                        data = json.load(fp)
                    sessions.append({
                        "session_id": data.get("session_id"),
                        "title": data.get("title"),
                        "user_request": data.get("user_request"),
                        "status": data.get("status"),
                        "created_at": data.get("created_at"),
                        "completed_at": data.get("completed_at"),
                        "message_count": data.get("message_count", 0),
                        "agent_count": data.get("agent_count", 0),
                    })
                except Exception:
                    continue
        except Exception as e:
            logger.error(f"[collab] Failed to list history: {e}")
        return sessions

    def get_history_session(self, session_id: str) -> Optional[Dict]:
        """获取历史会话详情"""
        filepath = os.path.join(self.history_dir, f"{session_id}.json")
        if not os.path.exists(filepath):
            return None
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"[collab] Failed to load history session {session_id}: {e}")
            return None

    # ========================================================================
    # P3: 协作结果导出
    # ========================================================================

    def export_session_markdown(self, session_id: str) -> str:
        """导出会话为 Markdown 格式"""
        ctx = self.sessions.get(session_id)
        if not ctx:
            # 尝试从历史加载
            data = self.get_history_session(session_id)
            if not data:
                return "# 会话不存在\n"
            return self._export_dict_to_markdown(data)

        return self._export_ctx_to_markdown(ctx)

    def _export_ctx_to_markdown(self, ctx: SharedContext) -> str:
        """从 SharedContext 导出 Markdown"""
        lines = []
        lines.append(f"# {ctx.title}")
        lines.append("")
        lines.append(f"- **用户请求**: {ctx.user_request}")
        lines.append(f"- **状态**: {ctx.status}")
        lines.append(f"- **创建时间**: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ctx.created_at))}")
        if ctx.completed_at:
            lines.append(f"- **完成时间**: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ctx.completed_at))}")
        lines.append(f"- **参与Agent**: {len(ctx.agents)} 个")
        lines.append(f"- **消息数**: {len(ctx.messages)}")
        lines.append("")

        # 共享黑板
        if ctx.blackboard:
            lines.append("## 📋 共享黑板")
            lines.append("")
            for k, v in ctx.blackboard.items():
                lines.append(f"- **{k}**: {v.get('value', '')}（{v.get('writer_name', '未知')}）")
            lines.append("")

        # 任务列表
        if ctx.tasks:
            lines.append("## 📋 任务列表")
            lines.append("")
            for task in ctx.tasks.values():
                status_icon = {"completed": "✅", "failed": "❌", "running": "🔄", "pending": "⏳", "assigned": "📌"}.get(task.state.value, "❓")
                lines.append(f"{status_icon} **{task.title}**（{task.assignee_name}）")
                if task.description:
                    lines.append(f"   - {task.description[:100]}")
                if task.result:
                    lines.append(f"   - 结果: {task.result[:200]}")
                lines.append("")

        # 对话记录
        lines.append("## 💬 对话记录")
        lines.append("")
        for msg in ctx.messages:
            if msg.sender_type == "user":
                lines.append(f"### 👤 用户")
            elif msg.sender_type == "system":
                lines.append(f"### ⚙️ 系统")
            else:
                avatar = msg.sender_avatar or "🤖"
                name = msg.sender_name or "Agent"
                lines.append(f"### {avatar} {name}")
            lines.append("")
            lines.append(msg.content or "")
            lines.append("")
            lines.append("---")
            lines.append("")

        return "\n".join(lines)

    def _export_dict_to_markdown(self, data: Dict) -> str:
        """从历史数据字典导出 Markdown"""
        lines = []
        lines.append(f"# {data.get('title', '未命名协作')}")
        lines.append("")
        lines.append(f"- **用户请求**: {data.get('user_request', '')}")
        lines.append(f"- **状态**: {data.get('status', '')}")
        lines.append(f"- **消息数**: {data.get('message_count', 0)}")
        lines.append("")

        # 对话记录
        messages = data.get("messages", [])
        if messages:
            lines.append("## 💬 对话记录")
            lines.append("")
            for msg in messages:
                avatar = msg.get("sender_avatar", "🤖")
                name = msg.get("sender_name", "未知")
                lines.append(f"### {avatar} {name}")
                lines.append("")
                lines.append(msg.get("content", ""))
                lines.append("")
                lines.append("---")
                lines.append("")

        return "\n".join(lines)

    # ========================================================================
    # P3: 人类介入点
    # ========================================================================

    def request_approval(self, session_id: str, question: str, agent_name: str = "") -> bool:
        """Agent 请求人类确认，暂停协作"""
        ctx = self.sessions.get(session_id)
        if not ctx:
            return False

        self.pending_approval[session_id] = {
            "question": question,
            "agent_name": agent_name,
            "requested_at": time.time(),
            "timeout": 300,  # 5分钟超时
        }

        # 发送系统消息通知
        from .types import CollabMessage, MessageType
        msg = CollabMessage(
            sender_type="system",
            sender_id="system",
            sender_name="系统",
            sender_avatar="⏸️",
            sender_color="#f59e0b",
            content=f"**{agent_name}** 请求人类确认：\n\n{question}\n\n请在下方回复确认或修改建议。",
            msg_type=MessageType.SYSTEM.value,
        )
        ctx.add_message(msg)
        self._broadcast_message(session_id, msg)

        logger.info(f"[collab] Session {session_id} waiting for human approval: {question[:50]}")
        return True

    def submit_approval(self, session_id: str, approved: bool, comment: str = "") -> bool:
        """人类提交确认结果"""
        if session_id not in self.pending_approval:
            return False

        pending = self.pending_approval.pop(session_id)
        ctx = self.sessions.get(session_id)
        if not ctx:
            return False

        # 发送人类回复消息
        from .types import CollabMessage, MessageType
        status_text = "✅ 已确认" if approved else "❌ 已拒绝"
        content = f"**人类回复**：{status_text}"
        if comment:
            content += f"\n\n{comment}"

        msg = CollabMessage(
            sender_type="user",
            sender_id="user",
            sender_name="人类",
            sender_avatar="👤",
            sender_color="#666",
            content=content,
            msg_type=MessageType.USER.value,
        )
        ctx.add_message(msg)
        self._broadcast_message(session_id, msg)

        logger.info(f"[collab] Session {session_id} approval submitted: approved={approved}")
        return True

    def is_waiting_approval(self, session_id: str) -> bool:
        """检查会话是否在等待人类确认"""
        return session_id in self.pending_approval


# 全局单例
engine = CollaborationEngine()

