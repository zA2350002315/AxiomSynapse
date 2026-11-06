"""
完整体多智能体协作 v2 - 协作会话核心
"""

import asyncio
import json
import logging
import os
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .agent import AgentInstance
from .message_bus import MessageBus
from .speech_scheduler import SpeechScheduler
from .types import (
    AgentRole,
    AgentState,
    CollabMessage,
    MessageType,
    PRESET_ROLES,
    SenderType,
    SessionConfig,
    SessionStatus,
    SpeechPriority,
)

# 项目根目录（app/collaboration_v2/session.py -> parents[2] = 项目根）
from app.app_paths import WRITABLE_DIR as _COLLAB_ROOT
_COLLAB_HISTORY_DIR = _COLLAB_ROOT / "data" / "collab_v2"

logger = logging.getLogger(__name__)


class CollaborationSession:
    """协作会话

    整合所有组件：
    - Agent 池：管理所有 Agent 实例
    - 消息总线：消息的接收、广播、持久化
    - 发言调度器：决定哪个 Agent 发言
    - 会话状态：运行/暂停/完成/停止
    - 终止条件：静默超时、最大轮次、人类停止
    """

    def __init__(
        self,
        session_id: Optional[str] = None,
        config: Optional[SessionConfig] = None,
        roles: Optional[List[str]] = None,
    ):
        self.session_id = session_id or f"collab_{uuid.uuid4().hex[:12]}"
        self.config = config or SessionConfig()
        self.status: SessionStatus = SessionStatus.RUNNING

        # 核心组件
        self.message_bus = MessageBus(self.session_id)
        self.speech_scheduler = SpeechScheduler()
        self.agents: Dict[str, AgentInstance] = {}

        # 发言调度
        self._speech_task: Optional[asyncio.Task] = None
        self._silence_timer: Optional[asyncio.Task] = None
        self._last_message_time: float = time.time()

        # 事件回调（由 API 层设置，用于 WebSocket 推送）
        self.on_message: Optional[Callable] = None
        self.on_agent_state: Optional[Callable] = None
        self.on_tool_call_start: Optional[Callable] = None
        self.on_tool_call_end: Optional[Callable] = None
        self.on_session_state: Optional[Callable] = None

        # 元数据
        self.created_at: float = time.time()
        self.completed_at: Optional[float] = None
        self.user_request: str = ""
        self._message_lock = asyncio.Lock()
        self._client_messages: Dict[str, CollabMessage] = {}
        self._user_deliveries: Dict[str, set] = {}
        self._inflight_user_messages = 0
        self._history_lock = asyncio.Lock()
        self._restored = False
        self.task_acceptance: Dict[str, Any] = {"status": "not_configured"}
        self.pending_approvals: Dict[str, Dict[str, Any]] = {}
        self._approval_lock = asyncio.Lock()

        # 初始化 Agent
        self._init_agents(roles or self.config.default_roles)

    def _init_agents(self, role_ids: List[str]) -> None:
        """初始化 Agent 实例"""
        for role_id in role_ids:
            if role_id not in PRESET_ROLES:
                logger.warning(f"[collab-v2] Unknown role: {role_id}")
                continue

            role = PRESET_ROLES[role_id]
            agent_id = f"agent_{role_id}_{uuid.uuid4().hex[:8]}"

            agent = AgentInstance(
                agent_id=agent_id,
                role=role,
                session_id=self.session_id,
                working_memory_limit=self.config.working_memory_limit,
            )
            agent.max_speeches = self.config.max_agent_speeches
            agent.dispatch_via_leader = "leader" in role_ids

            # 设置回调
            agent.on_state_change = self._on_agent_state_change
            agent.on_tool_call_start = self._on_tool_call_start
            agent.on_tool_call_end = self._on_tool_call_end
            agent.on_speech_start = self._on_agent_request_speech
            agent.on_approval_required = self._on_approval_required

            self.agents[agent_id] = agent
            logger.info(f"[collab-v2] Agent initialized: {agent.name} ({agent_id})")

    # ========================================================================
    # 会话控制
    # ========================================================================

    async def start(self, user_request: str) -> None:
        """启动协作会话

        Args:
            user_request: 用户请求
        """
        self.user_request = user_request
        self.status = SessionStatus.RUNNING
        self._last_message_time = time.time()

        # 先订阅消息总线（确保系统消息能被 Agent 收到）
        self.message_bus.subscribe(self._on_message)

        # 发布系统消息：会话开始
        await self.message_bus.publish(
            content=f"🚀 协作会话开始\n\n**用户请求**：{user_request}\n\n参与成员：{', '.join(a.name for a in self.agents.values())}",
            sender_type=SenderType.SYSTEM.value,
            sender_name="系统",
            msg_type=MessageType.SYSTEM.value,
        )

        # 启动发言调度循环
        self._speech_task = asyncio.create_task(self._speech_loop())

        # 启动静默超时检测
        self._silence_timer = asyncio.create_task(self._silence_watchdog())

        # 主动让 Leader 首先发言（回应用户请求）
        leader_agent = next((a for a in self.agents.values() if a.role.role_id == 'leader'), None)
        if leader_agent:
            await self.speech_scheduler.request_speech(leader_agent.agent_id, priority=10)
            logger.info(f'[collab-v2] Leader triggered to speak first')
        else:
            for agent in self.agents.values():
                await self.speech_scheduler.request_speech(agent.agent_id, priority=10)

        # 推送会话状态
        await self._push_session_state()

        logger.info(f"[collab-v2] Session started: {self.session_id}")

    def _cleanup_agents(self) -> None:
        """清理所有 agent 在主引擎上的线程级配置（工具组过滤 + no_plan），防内存泄漏。"""
        for agent in self.agents.values():
            try:
                agent.cleanup_engine_thread()
            except Exception as e:
                    logger.warning("操作失败: %s", e)

    def _cancel_background_tasks(self) -> None:
        """安全取消后台任务（speech_task / silence_timer）

        取消时跳过当前正在执行的任务，避免在协程内部 cancel 自己导致 RecursionError。
        """
        current_task = asyncio.current_task()
        for task_attr in ("_speech_task", "_silence_timer"):
            task = getattr(self, task_attr, None)
            if task and task is not current_task and not task.done():
                task.cancel()

    async def stop(self) -> None:
        """停止协作会话"""
        self.status = SessionStatus.STOPPED
        self.completed_at = time.time()

        # 安全取消后台任务（跳过当前任务，避免 RecursionError）
        for agent in self.agents.values():
            agent.cancel()
        self._cancel_background_tasks()
        tasks_to_cancel = []
        if self._speech_task and self._speech_task is not asyncio.current_task() and not self._speech_task.done():
            tasks_to_cancel.append(self._speech_task)
        if self._silence_timer and self._silence_timer is not asyncio.current_task() and not self._silence_timer.done():
            tasks_to_cancel.append(self._silence_timer)
        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)

        # 发布系统消息
        await self.message_bus.publish(
            content="⏹️ 协作会话已停止",
            sender_type=SenderType.SYSTEM.value,
            sender_name="系统",
            msg_type=MessageType.SYSTEM.value,
        )

        await self._push_session_state()

        # 保存到历史（异步，不阻塞事件循环）
        await self._save_snapshot()

        self._cleanup_agents()
        logger.info(f"[collab-v2] Session stopped: {self.session_id}")

    async def pause(self) -> None:
        """暂停协作会话"""
        if self.status == SessionStatus.RUNNING:
            self.status = SessionStatus.PAUSING
            await self.message_bus.publish(
                content="正在暂停，等待当前执行结束。",
                sender_type=SenderType.SYSTEM.value,
                sender_name="系统",
                msg_type=MessageType.SYSTEM.value,
            )
            await self._push_session_state()
            logger.info(f"[collab-v2] Session paused: {self.session_id}")

    async def _finish_pause(self) -> None:
        if self.status != SessionStatus.PAUSING:
            return
        self.status = SessionStatus.PAUSED
        await self.message_bus.publish(content="协作已暂停。", sender_type=SenderType.SYSTEM.value,
                                       sender_name="系统", msg_type=MessageType.SYSTEM.value)
        await self._push_session_state()

    async def _on_approval_required(self, agent_id: str, result: Dict[str, Any]) -> None:
        from synapse_agent.tracer import mask_secrets
        if self.status not in (SessionStatus.RUNNING, SessionStatus.PAUSING, SessionStatus.PAUSED):
            return
        self.pending_approvals[agent_id] = mask_secrets({"task": result.get("task"), "tool_call": result.get("tool_call") or {}})
        if self.status == SessionStatus.RUNNING:
            self.status = SessionStatus.PAUSING
        await self._save_snapshot()
        await self.message_bus.publish(content=f"{self.agents[agent_id].name} 的工具调用等待审批。",
            sender_type=SenderType.SYSTEM.value, sender_name="系统", msg_type=MessageType.SYSTEM.value)
        await self._push_session_state()

    async def resolve_approval(self, agent_id: str, decision: str) -> None:
        if decision not in ("approve", "reject"):
            raise ValueError("无效的审批决定")
        async with self._approval_lock:
            if self.status != SessionStatus.PAUSED or agent_id not in self.pending_approvals:
                raise ValueError("没有可处理的审批，请等待暂停完成")
            pending = self.pending_approvals[agent_id]
            if pending.get("resolution_state"):
                raise ValueError("审批结果尚未确认，请先核对已有操作，避免重复执行")
            agent = self.agents[agent_id]
            self.pending_approvals[agent_id] = {**pending, "resolution_state": "resolving", "decision": decision}
            try:
                await self._save_snapshot()
            except Exception:
                self.pending_approvals[agent_id] = pending
                raise
            await self._push_session_state()
            try:
                result = await agent.resolve_approval(decision)
                if not isinstance(result, dict) or result.get("error"):
                    raise RuntimeError(str(result.get("error") if isinstance(result, dict) else "审批处理失败"))
            except (Exception, asyncio.CancelledError) as exc:
                self.pending_approvals[agent_id] = {**pending, "resolution_state": "outcome_unknown", "decision": decision}
                try:
                    await asyncio.shield(self._save_snapshot())
                    await self._push_session_state()
                except Exception:
                    logger.exception("[collab-v2] 保存审批结果不确定状态失败")
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise ValueError("审批结果不确定，请先核对已有操作，避免重复执行") from exc
            if result.get("pending"):
                await self._on_approval_required(agent_id, result)
                return
            self.pending_approvals.pop(agent_id, None)
            if result.get("reply"):
                await self.message_bus.publish(content=result["reply"], sender_type=SenderType.AGENT.value,
                    sender_id=agent.agent_id, sender_name=agent.name, sender_avatar=agent.avatar,
                    sender_color=agent.color, msg_type=MessageType.TEXT.value)
            await self._save_snapshot()
            await self._push_session_state()

    async def resume(self) -> None:
        """恢复协作会话"""
        if self.status == SessionStatus.PAUSED:
            if self.pending_approvals:
                raise ValueError("请先处理待审批的工具调用")
            self.status = SessionStatus.RUNNING
            self._last_message_time = time.time()
            if self._restored:
                self._restored = False
                self.message_bus.subscribe(self._on_message)
                self._speech_task = asyncio.create_task(self._speech_loop())
                self._silence_timer = asyncio.create_task(self._silence_watchdog())
                for agent in self.agents.values():
                    agent.speech_count = 0
                coordinators = [a.agent_id for a in self.agents.values() if a.role.role_id == "leader"]
                await self.message_bus.publish(
                    content="任务恢复：请先检查已有文件和外部操作的实际状态，再决定未完成的工作，避免重复产生副作用。",
                    sender_type=SenderType.SYSTEM.value, sender_name="系统", msg_type=MessageType.SYSTEM.value,
                    metadata={"mentions": coordinators or list(self.agents)},
                )
            await self.message_bus.publish(
                content="▶️ 协作会话已恢复",
                sender_type=SenderType.SYSTEM.value,
                sender_name="系统",
                msg_type=MessageType.SYSTEM.value,
            )
            await self._push_session_state()
            logger.info(f"[collab-v2] Session resumed: {self.session_id}")

    # ========================================================================
    # 人类消息
    # ========================================================================

    async def send_user_message(
        self,
        content: str,
        mentions: Optional[List[str]] = None,
        client_message_id: Optional[str] = None,
    ) -> CollabMessage:
        """发送用户消息

        Args:
            content: 消息内容
            mentions: @提及的 Agent ID 列表

        Returns:
            创建的消息
        """
        self._inflight_user_messages += 1
        try:
            async with self._message_lock:
                previous = self._client_messages.get(client_message_id) if client_message_id else None
                if previous:
                    if previous.content != content or previous.metadata.get("mentions", []) != (mentions or []):
                        raise ValueError("消息标识已用于其他内容")
                if self.status not in (SessionStatus.RUNNING, SessionStatus.PAUSING, SessionStatus.PAUSED):
                    if previous and set(self.agents).issubset(self._user_deliveries.get(previous.msg_id, set())):
                        await self._save_snapshot()
                        return previous
                    raise ValueError("会话已结束，无法发送消息")
                if previous:
                    message = previous
                else:
                    message = await self._publish_user_message(content, mentions, client_message_id)
                if client_message_id and not previous:
                    self._client_messages[client_message_id] = message
                    if len(self._client_messages) > self.message_bus.MAX_MESSAGES:
                        old = self._client_messages.pop(next(iter(self._client_messages)))
                        self._user_deliveries.pop(old.msg_id, None)
                await self._save_snapshot()
                await self._on_message(message)
                content_lower = content.strip().lower()
                stop_keywords = ("停", "停止", "stop", "结束", "终止", "quit", "exit")
                if content_lower in stop_keywords:
                    await self.stop()
                await self._save_snapshot()
                return message
        finally:
            self._inflight_user_messages -= 1

    async def _publish_user_message(self, content, mentions, client_message_id):
        message = await self.message_bus.publish(
            content=content,
            sender_type=SenderType.HUMAN.value,
            sender_id="user",
            sender_name="你",
            sender_avatar="👤",
            sender_color="#6b7280",
            msg_type=MessageType.TEXT.value,
            metadata={"mentions": mentions or [], "client_message_id": client_message_id},
            notify=False,
        )

        self._last_message_time = time.time()

        return message

    async def interrupt(self) -> None:
        """打断当前发言者"""
        for agent in self.agents.values():
            if agent.is_busy():
                agent.cancel()
                await self.message_bus.publish(
                    content=f"⏹️ {agent.name} 被打断",
                    sender_type=SenderType.SYSTEM.value, sender_name="系统",
                    msg_type=MessageType.SYSTEM.value)

    # ========================================================================
    # 消息处理
    # ========================================================================

    async def _on_message(self, message: CollabMessage) -> None:
        """收到新消息时的处理"""
        await self._save_snapshot()
        # 推送到 WebSocket
        if self.on_message:
            try:
                result = self.on_message(message)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error(f"[collab-v2] on_message callback error: {e}")

        if message.msg_type in (MessageType.TOOL_CALL.value, MessageType.TOOL_RESULT.value):
            return

        if message.sender_type == SenderType.HUMAN.value:
            delivered = self._user_deliveries.setdefault(message.msg_id, set())
            for agent in self.agents.values():
                if agent.agent_id not in delivered:
                    await agent.on_message(message)
                    delivered.add(agent.agent_id)
            self._last_message_time = time.time()
            return

        # 并行通知所有 Agent
        async def _safe_agent_msg(agent, msg):
            try:
                await agent.on_message(msg)
            except Exception as e:
                logger.error(f"[collab-v2] Agent {agent.name} on_message error: {e}")
        await asyncio.gather(*[_safe_agent_msg(a, message) for a in self.agents.values()])

        self._last_message_time = time.time()

    # ========================================================================
    # 发言调度
    # ========================================================================

    async def _on_agent_request_speech(self, agent_id: str, priority: int) -> None:
        """Agent 请求发言"""
        if self.status not in (SessionStatus.RUNNING, SessionStatus.PAUSING, SessionStatus.PAUSED):
            return

        await self.speech_scheduler.request_speech(agent_id, priority)

    async def _speech_loop(self) -> None:
        """按就绪任务推进协作，成员交回结果后立即启动后续角色。"""
        active: Dict[str, asyncio.Task] = {}
        completed_turn = False

        async def speak(agent):
            try:
                content = await agent.generate_speech()
                if content and content.strip():
                    await self.message_bus.publish(
                        content=content, sender_type=SenderType.AGENT.value,
                        sender_id=agent.agent_id, sender_name=agent.name,
                        sender_avatar=agent.avatar, sender_color=agent.color,
                        msg_type=MessageType.TEXT.value,
                    )
                    return 1
            except Exception:
                logger.exception("[collab-v2] Agent %s speech error", agent.name)
            return 0

        def at_limit():
            return (self.config.max_speech_rounds > 0
                    and self.speech_scheduler.get_total_speeches() >= self.config.max_speech_rounds)

        try:
            while self.status in (SessionStatus.RUNNING, SessionStatus.PAUSING, SessionStatus.PAUSED):
                finished = [agent_id for agent_id, task in active.items() if task.done()]
                if finished:
                    completed_turn = True
                for agent_id in finished:
                    task = active.pop(agent_id)
                    if not task.cancelled():
                        task.result()

                if self.status == SessionStatus.PAUSING and not active:
                    await self._finish_pause()
                if self.status == SessionStatus.PAUSED:
                    await asyncio.sleep(0.1)
                    continue

                if self.status == SessionStatus.RUNNING and not at_limit():
                    for req in self.speech_scheduler.get_waiting_queue():
                        agent = self.agents.get(req.agent_id)
                        if not agent or (agent.max_speeches > 0 and agent.speech_count >= agent.max_speeches):
                            self.speech_scheduler.cancel_request(req.agent_id)
                            continue
                        if req.agent_id in active or agent.is_busy():
                            continue
                        self.speech_scheduler.cancel_request(req.agent_id)
                        self.speech_scheduler.increment_total_speeches()
                        active[req.agent_id] = asyncio.create_task(speak(agent))
                        completed_turn = False
                        if at_limit():
                            break

                if not active:
                    if self.status != SessionStatus.RUNNING:
                        continue
                    if self._inflight_user_messages:
                        await asyncio.sleep(0.05)
                        continue
                    if at_limit():
                        await self._final_synthesis()
                        if self.status == SessionStatus.RUNNING:
                            await self._complete()
                            return
                        continue
                    if completed_turn and self.speech_scheduler.get_waiting_count() == 0:
                        await self._complete()
                        return
                    await self.speech_scheduler.wait_for_speech_opportunity(timeout=1.0)
                    continue

                # Wake on either a new assignment or a finished member. Do not
                # wait for unrelated long-running work before advancing the queue.
                wake = asyncio.create_task(self.speech_scheduler.wait_for_speech_opportunity(timeout=1.0))
                try:
                    await asyncio.wait([*active.values(), wake], return_when=asyncio.FIRST_COMPLETED)
                finally:
                    wake.cancel()
                    await asyncio.gather(wake, return_exceptions=True)
        except asyncio.CancelledError:
            pass
        finally:
            # A stopped session owns and drains every in-flight speech task.
            for task in active.values():
                task.cancel()
            await asyncio.gather(*active.values(), return_exceptions=True)

    # ========================================================================
    # 静默超时检测
    # ========================================================================

    async def _silence_watchdog(self) -> None:
        """静默超时检测

        如果连续 silence_timeout 秒没有新消息，认为任务完成。
        """
        while self.status in (SessionStatus.RUNNING, SessionStatus.PAUSING, SessionStatus.PAUSED):
            try:
                if self.status in (SessionStatus.PAUSING, SessionStatus.PAUSED):
                    await asyncio.sleep(0.1)
                    continue
                await asyncio.sleep(5)  # 每5秒检查一次

                if self.status != SessionStatus.RUNNING:
                    continue

                elapsed = time.time() - self._last_message_time
                if elapsed >= self.config.silence_timeout:
                    # 检查是否还有 Agent 在发言或等待
                    if (
                        not self.speech_scheduler.is_speaking()
                        and self.speech_scheduler.get_waiting_count() == 0
                        and not any(a.is_busy() for a in self.agents.values())
                        and not self._inflight_user_messages
                    ):
                        logger.info(f"[collab-v2] Silence timeout ({elapsed:.1f}s), completing")
                        await self._complete()
                        return

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[collab-v2] Silence watchdog error: {e}")

    # ========================================================================
    # 会话完成
    # ========================================================================

    async def _complete(self) -> None:
        """完成协作会话"""
        self.status = SessionStatus.COMPLETED
        self.completed_at = time.time()

        # 发布系统消息
        await self.message_bus.publish(
            content="协作讨论已结束。任务结果及产物尚未配置验收，请检查后再确认。",
            sender_type=SenderType.SYSTEM.value,
            sender_name="系统",
            msg_type=MessageType.SYSTEM.value,
        )

        # 安全取消后台任务（跳过当前任务，避免 RecursionError）
        for agent in self.agents.values():
            agent.cancel()
        self._cancel_background_tasks()
        tasks_to_cancel = []
        if self._speech_task and self._speech_task is not asyncio.current_task() and not self._speech_task.done():
            tasks_to_cancel.append(self._speech_task)
        if self._silence_timer and self._silence_timer is not asyncio.current_task() and not self._silence_timer.done():
            tasks_to_cancel.append(self._silence_timer)
        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)

        await self._push_session_state()

        # 持久化（异步，不阻塞事件循环）
        await self._save_snapshot()

        self._cleanup_agents()
        logger.info(f"[collab-v2] Session completed: {self.session_id}")

    async def _final_synthesis(self) -> None:
        """让 Leader 做最终总结，避免轮次耗尽后没有交付物"""
        leader = None
        for a in self.agents.values():
            if a.role.role_id == "leader":
                leader = a
                break
        if not leader:
            return
        try:
            await self.set_state_for_agent(leader.agent_id, "thinking", "总结中...")
            content = await leader.generate_speech()
            if content and content.strip():
                await self.message_bus.publish(
                    content=content,
                    sender_type=SenderType.AGENT.value,
                    sender_id=leader.agent_id,
                    sender_name=leader.name,
                    sender_avatar=leader.avatar,
                    sender_color=leader.color,
                    msg_type=MessageType.TEXT.value,
                )
        except Exception as e:
            logger.error(f"[collab-v2] Final synthesis error: {e}")

    async def set_state_for_agent(self, agent_id: str, state: str, action: str = "") -> None:
        """设置 Agent 状态（供内部调用）"""
        agent = self.agents.get(agent_id)
        if agent and self.on_agent_state:
            try:
                await self.on_agent_state(agent_id, state, action)
            except Exception as e:
                    logger.warning("操作失败: %s", e)

    # ========================================================================
    # Agent 状态回调
    # ========================================================================

    async def _on_agent_state_change(
        self, agent_id: str, state: AgentState, action: Optional[str]
    ) -> None:
        """Agent 状态变化回调"""
        if self.on_agent_state:
            try:
                result = self.on_agent_state(agent_id, state, action)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error(f"[collab-v2] on_agent_state callback error: {e}")

    async def _on_tool_call_start(
        self, agent_id: str, tool_name: str, tool_args: Dict[str, Any], call_id: str = ""
    ) -> None:
        """工具调用开始回调"""
        agent = self.agents.get(agent_id)
        if agent:
            await self.message_bus.publish(
                content=tool_name, sender_type=SenderType.AGENT.value,
                sender_id=agent_id, sender_name=agent.name, sender_avatar=agent.avatar,
                sender_color=agent.color, msg_type=MessageType.TOOL_CALL.value,
                metadata={"tool_call": {"tool_name": tool_name, "tool_args": tool_args, "tool_call_id": call_id}},
            )
        if self.on_tool_call_start:
            try:
                result = self.on_tool_call_start(agent_id, tool_name, tool_args, call_id)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error(f"[collab-v2] on_tool_call_start callback error: {e}")

    async def _on_tool_call_end(
        self,
        agent_id: str,
        tool_name: str,
        result: Any,
        success: bool,
        call_id: str = "",
    ) -> None:
        """工具调用结束回调"""
        agent = self.agents.get(agent_id)
        if agent:
            await self.message_bus.publish(
                content=str(result), sender_type=SenderType.AGENT.value,
                sender_id=agent_id, sender_name=agent.name, sender_avatar=agent.avatar,
                sender_color=agent.color, msg_type=MessageType.TOOL_RESULT.value,
                metadata={"tool_result": {"tool_name": tool_name, "result": str(result), "success": success, "tool_call_id": call_id}},
            )
        if self.on_tool_call_end:
            try:
                result_coro = self.on_tool_call_end(agent_id, tool_name, result, success, call_id)
                if asyncio.iscoroutine(result_coro):
                    await result_coro
            except Exception as e:
                logger.error(f"[collab-v2] on_tool_call_end callback error: {e}")

    async def _push_session_state(self) -> None:
        """推送会话状态"""
        await self.refresh_acceptance()
        if self.on_session_state:
            try:
                state_data = self.get_status()
                result = self.on_session_state(state_data)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error(f"[collab-v2] on_session_state callback error: {e}")

    async def refresh_acceptance(self) -> None:
        acceptance = self.task_acceptance
        artifacts = acceptance.get("artifacts") or {}
        if acceptance.get("status") != "user_confirmed" or not artifacts:
            return
        def changed():
            from app.program.lifecycle import file_digest, workspace_file
            from app.sandbox import _workdir
            try:
                return any(file_digest(workspace_file(path, _workdir())) != expected for path, expected in artifacts.items())
            except (OSError, ValueError):
                return True
        if await asyncio.to_thread(changed) and self.task_acceptance is acceptance:
            invalidated = {**acceptance, "status": "invalidated", "reason": "已确认的产物发生变化或不可用，请重新检查。"}
            self.task_acceptance = invalidated
            try:
                await self._save_snapshot()
            except Exception:
                if self.task_acceptance is invalidated:
                    self.task_acceptance = acceptance
                raise

    # ========================================================================
    # 持久化
    # ========================================================================

    def _save_to_history(self) -> set:
        """保存会话到历史"""
        try:
            os.makedirs(_COLLAB_HISTORY_DIR, exist_ok=True)

            data = {
                "session_id": self.session_id,
                "owner_id": getattr(self, "owner_id", "local"),
                "user_request": self.user_request,
                "status": self.status.value,
                "config": asdict(self.config),
                "task_acceptance": self.task_acceptance,
                "pending_approvals": self.pending_approvals,
                "created_at": self.created_at,
                "completed_at": self.completed_at,
                "message_count": self.message_bus.get_message_count(),
                "agents": [a.get_status() for a in self.agents.values()],
                "messages": self.get_messages(limit=None),
            }
            data["message_count"] = max(data["message_count"], len(data["messages"]))

            filepath = _COLLAB_HISTORY_DIR / f"{self.session_id}.json"
            temporary = filepath.with_name(f"{filepath.name}.{uuid.uuid4().hex}.tmp")
            with open(temporary, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(temporary, filepath)

            logger.info(f"[collab-v2] Session saved to history: {filepath}")
            return {m["msg_id"] for m in data["messages"]}
        except Exception as e:
            logger.error(f"[collab-v2] Save history error: {e}")
            raise

    async def _save_snapshot(self) -> None:
        async with self._history_lock:
            write = asyncio.create_task(asyncio.to_thread(self._save_to_history))
            try:
                saved_ids = await asyncio.shield(write)
            except asyncio.CancelledError:
                await write
                raise
            self.message_bus.trim_persisted(saved_ids)

    @classmethod
    def from_snapshot(cls, data: Dict[str, Any]) -> "CollaborationSession":
        roles = [agent["role"] for agent in data.get("agents", [])]
        session = cls(session_id=data["session_id"], config=SessionConfig(**data.get("config", {})), roles=roles)
        session.owner_id = data.get("owner_id", "local")
        session.user_request = data.get("user_request", "")
        session.created_at = data.get("created_at", time.time())
        status = SessionStatus(data.get("status", SessionStatus.RUNNING.value))
        terminal = status in (SessionStatus.COMPLETED, SessionStatus.STOPPED, SessionStatus.FAILED)
        session.status = status if terminal else SessionStatus.PAUSED
        session.completed_at = data.get("completed_at") if terminal else None
        session.task_acceptance = data.get("task_acceptance", {"status": "not_configured"})
        session.pending_approvals = {
            key: ({**value, "resolution_state": "outcome_unknown"} if value.get("resolution_state") == "resolving" else value)
            for key, value in data.get("pending_approvals", {}).items()
        }
        session._restored = not terminal
        restored_agents = {}
        for agent, saved in zip(session.agents.values(), data.get("agents", [])):
            agent.agent_id = saved["agent_id"]
            agent.thread_id = f"collab-{session.session_id}-{agent.agent_id}"
            agent.memory.agent_id = agent.agent_id
            agent.speech_count = saved.get("speech_count", 0)
            restored_agents[agent.agent_id] = agent
        session.agents = restored_agents
        session.message_bus = MessageBus.from_dict({
            "session_id": session.session_id, "messages": data.get("messages", []),
            "message_count": data.get("message_count", len(data.get("messages", []))),
        })
        session.message_bus.trim_persisted(set(session.message_bus._msg_index))
        for message in session.message_bus.messages:
            if message.sender_type == SenderType.HUMAN.value and message.metadata.get("client_message_id"):
                session._client_messages[message.metadata["client_message_id"]] = message
            if message.msg_type not in (MessageType.TOOL_CALL.value, MessageType.TOOL_RESULT.value):
                for agent in session.agents.values():
                    if message.sender_id != agent.agent_id:
                        agent.memory.add_message(message)
        session.message_bus.subscribe(session._on_message)
        return session

    # ========================================================================
    # 查询方法
    # ========================================================================

    def get_status(self) -> Dict[str, Any]:
        """获取会话状态"""
        return {
            "session_id": self.session_id,
            "status": self.status.value,
            "task_acceptance": self.task_acceptance,
            "pending_approvals": self.pending_approvals,
            "interrupted": self._restored,
            "user_request": self.user_request,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "message_count": self.message_bus.get_message_count(),
            "agent_count": len(self.agents),
            "total_speeches": self.speech_scheduler.get_total_speeches(),
            "current_speaker": self.speech_scheduler.get_current_speaker(),
            "waiting_count": self.speech_scheduler.get_waiting_count(),
            "agents": [a.get_status() for a in self.agents.values()],
        }

    def get_agents(self) -> List[Dict[str, Any]]:
        """获取所有 Agent 状态"""
        return [a.get_status() for a in self.agents.values()]

    def get_messages(self, limit: Optional[int] = 50, offset: int = 0) -> List[Dict[str, Any]]:
        """获取消息列表"""
        filepath = _COLLAB_HISTORY_DIR / f"{self.session_id}.json"
        saved = json.loads(filepath.read_text(encoding="utf-8"))["messages"] if filepath.exists() else []
        messages = {m["msg_id"]: m for m in saved}
        messages.update((m.msg_id, m.to_dict()) for m in list(self.message_bus.messages))
        return list(messages.values())[offset:None if limit is None else offset + limit]

    def get_message_by_id(self, msg_id: str) -> Optional[CollabMessage]:
        message = self.message_bus.get_message_by_id(msg_id)
        if message is not None:
            return message
        return next((CollabMessage(**m) for m in self.get_messages(limit=None) if m["msg_id"] == msg_id), None)
