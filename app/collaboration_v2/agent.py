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

# 全局线程池（复用，避免每次创建/销毁）
_global_executor = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="collab-llm")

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
        self.speech_count: int = 0
        self.max_speeches: int = 50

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

    def _should_respond(self, message: CollabMessage) -> int:
        """判断是否需要响应，返回优先级

        Returns:
            0 = 不需要响应，>0 = 需要响应（数字越大优先级越高）
        """
        # 系统消息不响应（除非是任务分配，用中文名字匹配）
        if message.sender_type == SenderType.SYSTEM.value:
            if "任务" in message.content and self.name in message.content:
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
            # 其他 Agent 根据角色判断
            return self._role_relevance(message.content)

        # Agent 消息
        if message.sender_type == SenderType.AGENT.value:
            # 被 @ 了
            mentions = message.metadata.get("mentions", [])
            if self.agent_id in mentions or f"@{self.name}" in message.content:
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

            # Leader 的消息：其他 Agent 应该考虑响应
            if message.sender_id and "leader" in message.sender_id.lower():
                if self.role.role_id != "leader":
                    return self._role_relevance(message.content)

            # 其他 Agent 的消息：根据相关性判断
            return self._role_relevance(message.content) * 0.5  # 降低优先级

        return 0

    def _role_relevance(self, content: str) -> int:
        """根据角色判断内容相关性"""
        content_lower = content.lower()

        if self.role.role_id == "researcher":
            keywords = ["搜索", "调研", "数据", "事实", "查一下", "资料", "信息", "找"]
            if any(k in content_lower for k in keywords):
                return SpeechPriority.HAS_NEW_INFO
            return SpeechPriority.WANT_TO_ADD

        elif self.role.role_id == "analyst":
            keywords = ["分析", "解读", "建议", "方案", "对比", "评估", "怎么看", "为什么"]
            if any(k in content_lower for k in keywords):
                return SpeechPriority.HAS_NEW_INFO
            return SpeechPriority.WANT_TO_ADD

        elif self.role.role_id == "writer":
            keywords = ["写", "文档", "报告", "总结", "整理", "输出", "成文"]
            if any(k in content_lower for k in keywords):
                return SpeechPriority.HAS_NEW_INFO
            return 0  # 写手通常不主动发言

        elif self.role.role_id == "leader":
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
            # 构建 LLM 消息
            messages = self._build_llm_messages()

            # 调用 LLM（带工具调用循环）
            final_text = await self._call_llm_with_tools(messages)

            # 检查是否被打断
            if self._cancel_event.is_set():
                logger.info(f"[collab-v2] Agent {self.name} speech was cancelled")
                return ""

            # 发言
            await self.set_state(AgentState.TYPING, "发言中...")
            self.speech_count += 1
            self.last_speech_time = time.time()

            return final_text

        except Exception as e:
            logger.error(f"[collab-v2] Agent {self.name} generate_speech error: {e}")
            return f"[出错] {self.name} 生成回复时出错：{str(e)[:100]}"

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

    def _build_llm_messages(self) -> List[Dict[str, str]]:
        """构建 LLM 消息列表"""
        messages = []

        # 系统提示词
        system_content = self.system_prompt

        # 添加关键事实
        key_facts = self.memory.get_key_facts()
        if key_facts:
            system_content += "\n\n## 已掌握的关键事实\n" + "\n".join(
                f"- {f}" for f in key_facts[-10:]
            )

        messages.append({"role": "system", "content": system_content})

        # 工作记忆
        messages.extend(self.memory.get_context())

        return messages


    @staticmethod
    def _get_tool_call_info(tool_call):
        """兼容字典和对象两种格式的工具调用信息"""
        if isinstance(tool_call, dict):
            func = tool_call.get("function", {})
            if isinstance(func, dict):
                return func.get("name", ""), func.get("arguments", "{}"), tool_call.get("id", "")
            return getattr(func, "name", ""), getattr(func, "arguments", "{}"), tool_call.get("id", "")
        else:
            func = getattr(tool_call, "function", None)
            if func:
                if isinstance(func, dict):
                    return func.get("name", ""), func.get("arguments", "{}"), getattr(tool_call, "id", "")
                return getattr(func, "name", ""), getattr(func, "arguments", "{}"), getattr(tool_call, "id", "")
            return "", "", ""

    @staticmethod
    def _get_result_content(result):
        """兼容字典和对象两种格式的结果内容"""
        if isinstance(result, dict):
            return result.get("content", ""), result.get("tool_calls", [])
        return getattr(result, "content", ""), getattr(result, "tool_calls", [])

    async def _call_llm_with_tools(self, messages: List[Dict[str, str]]) -> str:
        """调用 LLM，支持工具调用循环"""
        from app.bootstrap import AGENT

        final_text = ""
        max_tool_rounds = 10

        for round_idx in range(max_tool_rounds):
            try:
                # 线程隔离调用 LLM
                result = await self._call_llm_thread_safe(messages)
            except Exception as e:
                logger.error(f"[collab-v2] LLM call error: {e}")
                return f"[出错] LLM 调用失败：{str(e)[:100]}"

            text, tool_calls = self._get_result_content(result)
            text = text or ""

            # 没有工具调用，直接返回
            if not tool_calls:
                final_text = text
                break

            # 有工具调用，执行工具
            first_name, _, _ = self._get_tool_call_info(tool_calls[0])
            await self.set_state(AgentState.WORKING, f"调用工具: {first_name}")

            # 添加 assistant 消息（只追加一次，包含所有工具调用）
            messages.append({"role": "assistant", "content": text, "tool_calls": tool_calls})

            for tool_call in tool_calls:
                tool_name, tool_args_str, tool_call_id = self._get_tool_call_info(tool_call)
                try:
                    tool_args = json.loads(tool_args_str or "{}")
                except json.JSONDecodeError:
                    tool_args = {}

                # 检查工具是否可用
                if "all" not in self.available_tools and tool_name not in self.available_tools:
                    tool_result = f"工具 {tool_name} 不在你的可用工具列表中"
                    success = False
                else:
                    # 执行工具
                    tool_result, success = await self._execute_tool(tool_name, tool_args)

                # 回调
                if self.on_tool_call_end:
                    try:
                        result = self.on_tool_call_end(self.agent_id, tool_name, tool_result, success)
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception as e:
                        logger.error(f"[collab-v2] on_tool_call_end error: {e}")

                # 添加工具结果消息
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "content": str(tool_result)[:2000],  # 截断
                })

            await self.set_state(AgentState.THINKING, "思考中...")

        return final_text or "[无输出]"

    async def _call_llm_thread_safe(self, messages):
        """线程安全的 LLM 调用

        在单独线程中执行，防止同步阻塞卡住主事件循环。
        带 120 秒超时。
        """
        from app.bootstrap import AGENT
        import concurrent.futures

        def _run_llm():
            """在单独线程中运行 LLM 调用"""
            import asyncio as _asyncio
            loop = _asyncio.new_event_loop()
            try:
                _asyncio.set_event_loop(loop)
                # 构建工具列表（按角色过滤）
                tools = None
                if self.available_tools:
                    try:
                        all_tools = AGENT._build_tools(f"collab-{self.agent_id}")
                        if "all" in self.available_tools:
                            tools = all_tools
                        else:
                            tools = [t for t in all_tools if t.get("function", {}).get("name", "") in self.available_tools]
                    except Exception as e:
                        logger.warning(f"[collab-v2] Build tools error: {e}")

                # 调用 LLM
                chat_kwargs = {
                    "messages": messages,
                    "model": AGENT.model if self.model == "default" else self.model,
                }
                if tools is not None:
                    chat_kwargs["tools"] = tools
                return loop.run_until_complete(AGENT.router.chat(**chat_kwargs))
            finally:
                loop.close()

        loop = asyncio.get_event_loop()
        future = loop.run_in_executor(_global_executor, _run_llm)
        try:
            result = await asyncio.wait_for(future, timeout=120)
            return result
        except asyncio.TimeoutError:
            raise TimeoutError("LLM 调用超时（120秒）")

    async def _execute_tool(self, tool_name: str, tool_args: Dict[str, Any]) -> tuple:
        """执行工具

        Returns:
            (result, success)
        """
        from app.bootstrap import AGENT

        # 回调：工具调用开始
        if self.on_tool_call_start:
            try:
                result = self.on_tool_call_start(self.agent_id, tool_name, tool_args)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error(f"[collab-v2] on_tool_call_start error: {e}")

        try:
            # 执行工具（acall_with 返回对象有 .ok/.result/.error 属性）
            result = await AGENT.registry.acall_with(tool_name, tool_args)
            if hasattr(result, 'ok'):
                if result.ok:
                    return str(getattr(result, 'result', result))[:4000], True
                else:
                    error_msg = str(getattr(result, 'error', 'Unknown error'))[:200]
                    return f"工具执行失败：{error_msg}", False
            else:
                return str(result)[:4000], True
        except Exception as e:
            logger.error(f"[collab-v2] Tool {tool_name} error: {e}")
            return f"工具执行出错：{str(e)[:200]}", False

    # ========================================================================
    # 工具方法
    # ========================================================================

    def cancel(self) -> None:
        """取消当前发言（打断）"""
        self._cancel_event.set()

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
