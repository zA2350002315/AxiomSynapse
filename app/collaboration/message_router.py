"""多智能体协作 - 消息路由（@提及解析、触发Agent响应）"""
import re
import asyncio
import logging
from typing import Dict, List, Optional, Tuple, Callable, Any

from .types import CollabMessage, AgentInstance, MessageType
from .shared_context import SharedContext
from .agent_pool import AgentPool

logger = logging.getLogger(__name__)


class MessageRouter:
    """消息路由器

    负责：
    - 解析消息中的@提及
    - 触发被@Agent的响应
    - 消息分发（根据消息类型触发不同动作）
    """

    # @提及正则：匹配 @角色名 或 @Agent名称
    # 支持中文和英文名称，直到空格或标点
    MENTION_PATTERN = re.compile(r'@([\u4e00-\u9fa5a-zA-Z0-9_]+)')

    def __init__(self, context: SharedContext, agent_pool: AgentPool):
        self.context = context
        self.agent_pool = agent_pool
        self._on_message: Optional[Callable[[CollabMessage], None]] = None
        self._responding_agents: set = set()  # 正在响应的Agent ID（防止重复触发）

    def set_message_callback(self, callback: Callable[[CollabMessage], None]):
        """设置消息回调（用于推送到前端）"""
        self._on_message = callback

    # ========================================================================
    # @提及解析
    # ========================================================================

    def parse_mentions(self, content: str) -> List[str]:
        """解析消息中的@提及，返回匹配的名称列表"""
        return self.MENTION_PATTERN.findall(content)

    def resolve_mention_to_agent(self, mention_name: str) -> Optional[AgentInstance]:
        """将@提及的名称解析为Agent实例

        匹配优先级：
        1. 精确匹配角色ID（leader/researcher/analyst/writer/surveyor）
        2. 精确匹配角色名称（Leader/研究员/分析师/写手/调研员）
        3. 模糊匹配角色名称（包含关系）
        """
        mention_lower = mention_name.lower()

        # 1. 精确匹配角色ID
        for agent in self.context.list_agents():
            if agent.role and agent.role.role_id.lower() == mention_lower:
                return agent

        # 2. 精确匹配角色名称
        for agent in self.context.list_agents():
            if agent.role and agent.role.name.lower() == mention_lower:
                return agent

        # 3. 模糊匹配（包含关系）
        for agent in self.context.list_agents():
            if agent.role:
                if (mention_lower in agent.role.name.lower() or
                        agent.role.name.lower() in mention_lower):
                    return agent

        return None

    def resolve_mentions(self, content: str) -> Tuple[List[str], List[AgentInstance]]:
        """解析消息中的所有@提及，返回（提及名称列表, 匹配的Agent列表）"""
        mentions = self.parse_mentions(content)
        agents = []
        for mention in mentions:
            agent = self.resolve_mention_to_agent(mention)
            if agent:
                agents.append(agent)
        return mentions, agents

    # ========================================================================
    # 消息处理
    # ========================================================================

    async def process_message(self, message: CollabMessage) -> CollabMessage:
        """处理一条消息

        1. 解析@提及
        2. 触发被@Agent的响应（异步，不阻塞）
        3. 返回处理后的消息
        """
        # 解析@提及
        mentions, mentioned_agents = self.resolve_mentions(message.content)
        message.mentions = [a.agent_id for a in mentioned_agents]

        if mentioned_agents:
            logger.info(f"[collab] Message mentions: {[a.role.name for a in mentioned_agents if a.role]}")
            # 异步触发被@Agent的响应
            asyncio.create_task(self._trigger_mention_responses(message, mentioned_agents))

        return message

    async def _trigger_mention_responses(self, message: CollabMessage,
                                           mentioned_agents: List[AgentInstance]):
        """触发被@Agent的响应

        每个被@的Agent独立响应，响应结果发送到群聊。
        """
        sender_name = message.sender_name or "Unknown"

        for agent in mentioned_agents:
            # 防止自己@自己
            if agent.agent_id == message.sender_id:
                continue

            # 防止重复响应（如果正在响应中，跳过）
            if agent.agent_id in self._responding_agents:
                continue

            self._responding_agents.add(agent.agent_id)

            try:
                # Agent响应
                response = await self.agent_pool.respond_to_mention(
                    agent.agent_id, sender_name, message.content
                )

                if response and response.strip():
                    # 发送响应消息到群聊
                    response_msg = CollabMessage(
                        sender_type="agent",
                        sender_id=agent.agent_id,
                        sender_name=agent.role.name if agent.role else "Agent",
                        sender_avatar=agent.role.avatar if agent.role else "🤖",
                        sender_color=agent.role.color if agent.role else "#999",
                        content=response.strip(),
                        msg_type=MessageType.TEXT.value,
                    )
                    self.context.add_message(response_msg)
                    if self._on_message:
                        self._on_message(response_msg)

                    # 递归处理响应消息中的@提及（可能形成链式讨论）
                    # 限制递归深度，防止无限循环
                    await self._process_response_mentions(response_msg, depth=1)

            except Exception as e:
                logger.error(f"[collab] Mention response failed for agent {agent.agent_id}: {e}")
            finally:
                self._responding_agents.discard(agent.agent_id)

    async def _process_response_mentions(self, message: CollabMessage, depth: int = 0,
                                          max_depth: int = 3):
        """递归处理响应消息中的@提及

        限制最大递归深度（3层），防止Agent之间无限互相@，同时保证讨论充分。
        """
        if depth >= max_depth:
            return

        mentions, mentioned_agents = self.resolve_mentions(message.content)
        if not mentioned_agents:
            return

        # 过滤掉已经在响应中的Agent，防止循环
        new_agents = [a for a in mentioned_agents
                       if a.agent_id != message.sender_id
                       and a.agent_id not in self._responding_agents]

        if not new_agents:
            return

        await self._trigger_mention_responses(message, new_agents)

    # ========================================================================
    # 用户消息处理
    # ========================================================================

    async def process_user_message(self, content: str,
                                    mentions: Optional[List[str]] = None) -> CollabMessage:
        """处理用户发送的消息

        Args:
            content: 消息内容
            mentions: 用户主动@的Agent ID列表（可选）

        Returns:
            创建的用户消息
        """
        # 解析内容中的@提及
        content_mentions, content_agents = self.resolve_mentions(content)
        all_mention_ids = [a.agent_id for a in content_agents]
        if mentions:
            all_mention_ids.extend(mentions)

        # 创建用户消息
        user_msg = CollabMessage(
            sender_type="user",
            sender_id="user",
            sender_name="用户",
            sender_avatar="👤",
            sender_color="#666",
            content=content,
            mentions=list(set(all_mention_ids)),
            msg_type=MessageType.USER.value,
        )
        self.context.add_message(user_msg)

        if self._on_message:
            self._on_message(user_msg)

        # 如果用户@了特定Agent，触发响应
        if content_agents:
            asyncio.create_task(self._trigger_mention_responses(user_msg, content_agents))

        return user_msg

    # ========================================================================
    # 系统消息
    # ========================================================================

    def send_system_message(self, content: str,
                            msg_type: str = MessageType.SYSTEM.value,
                            metadata: Optional[Dict] = None) -> CollabMessage:
        """发送系统消息"""
        sys_msg = CollabMessage(
            sender_type="system",
            sender_id="system",
            sender_name="系统",
            sender_avatar="⚙️",
            sender_color="#999",
            content=content,
            msg_type=msg_type,
            metadata=metadata or {},
        )
        self.context.add_message(sys_msg)
        if self._on_message:
            self._on_message(sys_msg)
        return sys_msg
