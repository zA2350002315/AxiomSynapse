"""
完整体多智能体协作 v2 - Agent 实例核心逻辑
"""

import asyncio
import concurrent.futures
import json
import logging
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from .memory import AgentMemory
from .types import (
    AgentRole,
    AgentState,
    CollabMessage,
    MessageType,
    SenderType,
    SpeechPriority,
    ToolCall,
)

# 按角色收窄工具面（MCP 组名；本地工具始终可用）。减小每步 prompt + 避免重复调研。
# [] = 仅本地工具（无 MCP）；None = 全量（不设覆盖）。
ROLE_TOOL_GROUPS: Dict[str, Optional[List[str]]] = {
    "leader": ["tavily", "fetch", "context7"],  # 只联网，不碰本地执行/文件
    "researcher": None,                          # 和主引擎一致（全量）
    "analyst": ["tavily", "filesystem"],         # 可搜数据 + 读文件
    "writer": ["filesystem"],                    # 只写文件
}

logger = logging.getLogger(__name__)


class AgentInstance:
    """完整体 Agent 实例

    每个 Agent 是独立、完整的智能体：
    - 独立身份（名字、头像、角色、性格）
    - 独立记忆（工作记忆、短期记忆、长期记忆）
    - 独立工具集（可配置每个 Agent 能用什么工具）
    - 独立决策能力（自主判断何时发言、说什么、是否调工具）
    - 独立状态机（idle/thinking/typing/working/waiting）
    """

    def __init__(
        self,
        agent_id: str,
        role: AgentRole,
        session_id: str,
        working_memory_limit: int = 20,
    ):
        # 身份
        self.agent_id = agent_id
        self.role = role
        self.session_id = session_id
        # 主引擎线程：每个协作 agent 独立 thread_id，主引擎按 thread 加锁，天然并行
        self.thread_id = f"collab-{session_id}-{agent_id}"
        self._seen_msg_ids: set = set()
        self._turn: int = 0
        self.name = role.name
        self.avatar = role.avatar
        self.color = role.color
        self.personality = role.personality

        # 状态
        self.state: AgentState = AgentState.IDLE
        self.current_action: Optional[str] = None
        self.last_active_at: float = time.time()

        # 记忆
        self.memory = AgentMemory(
            agent_id=agent_id,
            working_memory_limit=working_memory_limit,
        )

        # 工具
        self.available_tools: List[str] = list(role.available_tools)
        self.tool_call_history: List[ToolCall] = []

        # LLM 配置
        self.model = role.model
        self.temperature = role.temperature
        self.max_tokens = role.max_tokens
        self.system_prompt = role.system_prompt

        # 发言控制
        self.last_speech_time: float = 0
        self._last_speech_time: Dict[str, float] = {}  # agent_id -> 上次发言时间（冷却控制）
        self.speech_count: int = 0
        self.max_speeches: int = 0

        # 内部状态
        self._is_processing: bool = False
        self._pending_tool_calls: List[ToolCall] = []
        self._cancel_event = threading.Event()  # 用于打断 LLM 调用
        self._pending_messages: List[CollabMessage] = []  # 处理期间到达的消息

        # 回调（由 Session 设置）
        self.on_state_change: Optional[callable] = None
        self.on_tool_call_start: Optional[callable] = None
        self.on_tool_call_end: Optional[callable] = None
        self.on_speech_start: Optional[callable] = None
        self.on_speech_end: Optional[callable] = None
        self.on_approval_required: Optional[callable] = None

    # ========================================================================
    # 状态管理
    # ========================================================================

    async def set_state(self, state: AgentState, action: Optional[str] = None) -> None:
        """设置 Agent 状态"""
        old_state = self.state
        self.state = state
        self.current_action = action
        self.last_active_at = time.time()

        if old_state != state and self.on_state_change:
            try:
                result = self.on_state_change(self.agent_id, state, action)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error(f"[collab-v2] on_state_change error: {e}")

    def is_busy(self) -> bool:
        """是否正在处理"""
        return self._is_processing or self.state in (
            AgentState.THINKING,
            AgentState.TYPING,
            AgentState.WORKING,
        )

    # ========================================================================
    # 消息处理
    # ========================================================================

    async def on_message(self, message: CollabMessage) -> None:
        """收到新消息时的处理

        1. 添加到记忆
        2. 判断是否需要响应
        3. 如果需要，申请发言
        """
        # 不处理自己发的消息
        if message.sender_id == self.agent_id:
            return

        # 添加到记忆
        if not any(item.msg_id == message.msg_id for item in self.memory.short_term_memory):
            self.memory.add_message(message)

        # 如果正在处理，加入待处理队列，处理完成后再检查
        if self._is_processing:
            self._pending_messages.append(message)
            return

        # 判断是否需要响应
        priority = self._should_respond(message)
        if priority > 0:
            # 申请发言（由 Session 处理队列）
            if self.on_speech_start:
                try:
                    result = self.on_speech_start(self.agent_id, priority)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception as e:
                    logger.error(f"[collab-v2] on_speech_start error: {e}")
                    if message.sender_type == SenderType.HUMAN.value:
                        raise

    def _should_respond(self, message: CollabMessage) -> int:
        """判断是否需要响应，返回优先级

        Returns:
            0 = 不需要响应，>0 = 需要响应（数字越大优先级越高）
        """
        # System notices can quote the user task and list every member. Only
        # explicit assignments should schedule a model call.
        if message.sender_type == SenderType.SYSTEM.value:
            if (self.agent_id in message.metadata.get("mentions", [])
                    or f"@{self.name}" in message.content):
                return SpeechPriority.DIRECTLY_RELATED
            return 0

        # 人类消息：所有 Agent 都应该考虑响应
        if message.sender_type == SenderType.HUMAN.value:
            # 被 @ 了
            mentions = message.metadata.get("mentions", [])
            if self.agent_id in mentions or self.name in message.content:
                return SpeechPriority.MENTIONED
            # Leader 总是响应人类消息
            if self.role.role_id == "leader":
                return SpeechPriority.DIRECTLY_RELATED
            # A leader coordinates the initial request; specialists start when assigned.
            if getattr(self, "dispatch_via_leader", False):
                return 0
            return self._role_relevance(message.content)

        # Agent 消息
        if message.sender_type == SenderType.AGENT.value:
            if message.msg_type != MessageType.TEXT.value:
                return 0
            # 被点名：@名字、元数据 mentions、或正文直接出现本角色名（如 "研究员："）
            mentions = message.metadata.get("mentions", [])
            if (self.agent_id in mentions
                    or f"@{self.name}" in message.content):
                return SpeechPriority.MENTIONED

            # 被回复了
            reply_to = message.metadata.get("reply_to", "")
            if reply_to:
                # 检查是否是回复我的消息
                last_my_msg = None
                for msg in reversed(self.memory.short_term_memory):
                    if msg.sender_id == self.agent_id:
                        last_my_msg = msg
                        break
                if last_my_msg and last_my_msg.msg_id == reply_to:
                    return SpeechPriority.REPLIED

            # Specialists do not re-enter merely because a report contains keywords.
            # The coordinator still reviews member output and decides the next step.
            if self.role.role_id == "leader":
                return SpeechPriority.DIRECTLY_RELATED
            return 0

        return 0

    def _role_relevance(self, content: str) -> int:
        """根据角色判断内容相关性"""
        content_lower = content.lower()

        if self.role.role_id == "researcher":
            keywords = ["搜索", "调研", "数据", "事实", "查一下", "资料", "信息", "找"]
            if any(k in content_lower for k in keywords):
                return SpeechPriority.HAS_NEW_INFO
            return 0  # 无相关关键词不主动发言，避免附和循环

        elif self.role.role_id == "analyst":
            keywords = ["分析", "解读", "建议", "方案", "对比", "评估", "怎么看", "为什么"]
            if any(k in content_lower for k in keywords):
                return SpeechPriority.HAS_NEW_INFO
            return 0  # 无相关关键词不主动发言，避免附和循环

        elif self.role.role_id == "writer":
            keywords = ["写", "文档", "报告", "总结", "整理", "输出", "成文"]
            if any(k in content_lower for k in keywords):
                return SpeechPriority.HAS_NEW_INFO
            return 0  # 写手通常不主动发言

        elif self.role.role_id == "leader":
            # Leader 不立即响应每条 Agent 消息：冷却时间内不重复发言
            now = time.time()
            last = self._last_speech_time.get(self.agent_id, 0)
            cooldown = 5.0
            if now - last < cooldown:
                return 0  # 冷却期内不主动发言
            return SpeechPriority.DIRECTLY_RELATED

        return 0

    # ========================================================================
    # 发言生成
    # ========================================================================

    async def generate_speech(self) -> str:
        """生成发言内容

        1. 思考（调用 LLM）
        2. 可能调用工具
        3. 返回最终发言内容
        """
        if self._is_processing:
            return ""

        self._is_processing = True
        self._cancel_event.clear()  # 清除取消标记
        await self.set_state(AgentState.THINKING, "思考中...")

        try:
            # 直接复用普通模式成熟引擎（工具/重试/熔断/历史裁剪/压缩全在内）
            final_text = await self._run_via_engine()

            # 检查是否被打断
            if self._cancel_event.is_set():
                logger.info(f"[collab-v2] Agent {self.name} speech was cancelled")
                return ""

            if not final_text or not final_text.strip():
                return ""

            # [PASS] 过滤：无增量信息，不发布消息（收敛机制）
            if final_text and final_text.strip().upper().replace(" ", "") in ("[PASS]", "PASS"):
                logger.info(f"[collab-v2] Agent {self.name} PASS (no new info)")
                return ""

            # 发言
            await self.set_state(AgentState.TYPING, "发言中...")
            self.speech_count += 1
            self.last_speech_time = time.time()
            self._last_speech_time[self.agent_id] = time.time()

            return final_text

        except Exception as e:
            logger.error(f"[collab-v2] Agent {self.name} generate_speech error: {type(e).__name__}: {repr(e)[:300]}", exc_info=True)
            return f"[出错] {self.name} 生成回复时出错：{type(e).__name__}: {str(e)[:100]}"

        finally:
            self._is_processing = False
            await self.set_state(AgentState.IDLE)
            # 处理期间到达的待处理消息
            await self._process_pending_messages()

    async def _process_pending_messages(self) -> None:
        """处理期间到达的待处理消息"""
        if not self._pending_messages:
            return
        pending = self._pending_messages.copy()
        self._pending_messages.clear()
        for msg in pending:
            priority = self._should_respond(msg)
            if priority > 0 and self.on_speech_start:
                try:
                    result = self.on_speech_start(self.agent_id, priority)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception as e:
                    logger.error(f"[collab-v2] pending message trigger error: {e}")

    @staticmethod
    def _format_transcript(msgs) -> str:
        """把群聊消息格式化成文本"""
        lines = []
        for m in msgs:
            if m.sender_type == "system":
                lines.append(f"[系统] {m.content}")
            else:
                lines.append(f"[{m.sender_name}]: {m.content}")
        return "\n".join(lines)

    def _build_engine_user_message(self) -> str:
        """构造喂给主引擎 AGENT.run 的 user_message。

        主引擎按 thread_id 维护各自历史，因此首轮给完整背景，
        后续轮只喂群聊里的新消息，避免重复堆叠。
        """
        all_msgs = self.memory.short_term_memory
        new_msgs = [m for m in all_msgs if m.msg_id not in self._seen_msg_ids]
        # 是否在新消息里被点名/分工
        named = any(
            self.agent_id in m.metadata.get("mentions", [])
            or f"@{self.name}" in m.content
            or (m.sender_type == SenderType.HUMAN.value and self.name in m.content)
            for m in new_msgs
        )
        duty = (
            "上面的消息里明确点名/分工给你了，你必须站在「{}」角色独立完成你负责的部分，"
            "给出实质内容，不要推给别人、不要只说同意。".format(self.name)
            if named else
            "如果没有任何新的增量（只是同意、附和、重复已有结论），只输出 [PASS] 三个字符。"
        )
        guidance = {
            "leader": "先用一条短消息明确目标和分工，用 @成员名 派发；研究由研究员完成，不重复检索。收到结果后只检查关键缺口，没有缺口就直接汇总结论，不再逐一征求同意。",
            "researcher": "复用群聊已有来源，只对缺失事实补查。交付关键事实、来源和未确认项，不重述完整任务或替写手撰写报告。",
            "writer": "等到明确分工和资料到位再成文。不重复研究，不在每次成员发言后改写整份文档；完整长报告写入产物文件，聊天只给结论、文件路径与未决项。",
            "analyst": "只给新增判断和关键依据，不复制已有数据表；缺少关键证据时明确指出缺口。",
        }.get(self.role.role_id, "只交付分工内的新增内容。")
        brevity = (
            "协作效率要求：中间发言通常不超过 200 字，优先列 3—5 条；不要逐段转述其他成员。"
            "用户明确要求详细内容时按要求交付，必要证据与验收不能省略；长篇正文优先作为文件产物。"
            "没有新结论、明确分工或实质风险时只输出 [PASS]。" + guidance
        )
        from app.sandbox import _workdir
        tail = (
            f"\n\n# 现在轮到你「{self.name}」发言\n"
            f"当前工作目录：{_workdir()}。除非用户指定其他位置，文件产物应保存在此目录。\n"
            f"你的职责：{self.role.description}。需要查资料/跑工具就直接调用。{duty}\n{brevity}"
        )
        if self._turn == 0:
            return (
                f"# 你的角色设定\n{self.system_prompt}\n\n"
                f"# 群聊记录\n{self._format_transcript(all_msgs)}"
                + tail
            )
        return f"# 群聊新消息\n{self._format_transcript(new_msgs)}" + tail

    async def _forward_tool_trace(self, records, seen) -> None:
        for record in records:
            if record.get("thread_id") != self.thread_id or not record.get("tool") or id(record) in seen:
                continue
            seen.add(id(record))
            tool = record["tool"]
            for call in tool.get("calls") or [tool]:
                try:
                    name = call.get("name") or "工具"
                    call_id = uuid.uuid4().hex
                    if self.on_tool_call_start:
                        await self.on_tool_call_start(self.agent_id, name, call.get("args") or {}, call_id)
                    if self.on_tool_call_end:
                        await self.on_tool_call_end(self.agent_id, name,
                            call.get("result_preview") or call.get("error") or "工具已完成，详细输出未记录。", call.get("ok") is True, call_id)
                except Exception as exc:
                    logger.warning("[collab-v2] 无法转发工具结果: %s", exc)

    async def _run_via_engine(self) -> str:
        """走普通模式的成熟主引擎链路，返回 reply 文本。

        关键：主引擎（含全部 MCP stdio 传输）绑定在 bootstrap 的常驻 _LOOP 线程上，
        必须用 run_async 把整段 run 提交回 _LOOP 执行；若直接在协作会话所在的
        uvicorn 循环上 await AGENT.run()，会跨事件循环操作 MCP 传输，触发
        "transport write blocked" / tools/call 35s 超时。to_thread 仅用于避免
        run_async 的同步阻塞卡住 uvicorn 循环。
        """
        import asyncio as _aio
        from app.bootstrap import ensure_agent

        # 懒启动主引擎（幂等 + 内部加锁；丢线程避免阻塞事件循环）
        await _aio.to_thread(ensure_agent)
        from app.bootstrap import AGENT

        message_ids = {m.msg_id for m in self.memory.short_term_memory if m.msg_id not in self._seen_msg_ids}
        user_msg = self._build_engine_user_message()
        model = None if self.model == "default" else self.model
        # 按角色收窄该线程的工具面（线程级，不影响普通聊天和其他 agent）
        groups = ROLE_TOOL_GROUPS.get(self.role.role_id)

        async def _drive():
            if groups is not None:
                AGENT.set_thread_tool_groups(self.thread_id, groups)
            AGENT.set_thread_no_plan(self.thread_id, True)
            return await AGENT.run(self.thread_id, user_msg, model=model)

        result = await self._execute_engine(AGENT, _drive())
        if not isinstance(result, dict):
            return ""
        if result.get("error"):
            return f"[出错] {str(result['error'])[:120]}"
        self._seen_msg_ids.update(message_ids)
        self._turn += 1
        if result.get("pending"):
            if self.on_approval_required:
                await self.on_approval_required(self.agent_id, result)
            return ""
        return result.get("reply", "") or ""

    async def _execute_engine(self, engine, operation):
        from app.bootstrap import await_engine
        tracer = getattr(engine, "tracer", None)
        seen = {id(record) for record in tracer.events()} if tracer else set()
        self._engine_task = asyncio.create_task(await_engine(operation))
        async def forward_trace():
            while True:
                if tracer:
                    try:
                        await self._forward_tool_trace(tracer.events(), seen)
                    except RuntimeError:
                        pass
                await asyncio.sleep(0.2)
        trace_task = asyncio.create_task(forward_trace())
        try:
            return await self._engine_task
        except asyncio.CancelledError:
            if self._cancel_event.is_set():
                return {"error": "操作已取消"}
            raise
        finally:
            trace_task.cancel()
            await asyncio.gather(trace_task, return_exceptions=True)
            if tracer:
                try:
                    await self._forward_tool_trace(tracer.events(), seen)
                except RuntimeError:
                    logger.warning("[collab-v2] 无法读取最终工具轨迹")
            self._engine_task = None

    async def resolve_approval(self, decision: str) -> Dict[str, Any]:
        from app.bootstrap import ensure_agent
        await asyncio.to_thread(ensure_agent)
        from app.bootstrap import AGENT
        async def _drive():
            groups = ROLE_TOOL_GROUPS.get(self.role.role_id)
            if groups is not None:
                AGENT.set_thread_tool_groups(self.thread_id, groups)
            AGENT.set_thread_no_plan(self.thread_id, True)
            if self.thread_id not in AGENT.sessions:
                from app import session_io
                await session_io.restore_session(AGENT, self.thread_id)
            return await AGENT.resume(self.thread_id, decision=decision, model=None if self.model == "default" else self.model)
        self._cancel_event.clear()
        return await self._execute_engine(AGENT, _drive())


    # ========================================================================
    # 工具方法
    # ========================================================================

    def cleanup_engine_thread(self) -> None:
        """会话结束时清理该 agent 在主引擎上的线程级配置（工具组过滤 + no_plan）。"""
        try:
            from app.bootstrap import AGENT
            AGENT.set_thread_tool_groups(self.thread_id, None)
            AGENT.set_thread_no_plan(self.thread_id, False)
        except Exception as e:
                logger.warning("操作失败: %s", e)

    def cancel(self) -> None:
        """取消当前发言（打断）"""
        self._cancel_event.set()
        task = getattr(self, "_engine_task", None)
        if task and not task.done():
            task.cancel()

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "agent_id": self.agent_id,
            "role_id": self.role.role_id,
            "name": self.name,
            "avatar": self.avatar,
            "color": self.color,
            "state": self.state.value,
            "current_action": self.current_action,
            "speech_count": self.speech_count,
            "available_tools": self.available_tools,
            "memory": self.memory.to_dict(),
        }

    def get_status(self) -> Dict[str, Any]:
        """获取 Agent 状态（用于前端显示）"""
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "avatar": self.avatar,
            "color": self.color,
            "role": self.role.role_id,
            "state": self.state.value,
            "current_action": self.current_action,
            "speech_count": self.speech_count,
            "last_active_at": self.last_active_at,
        }
