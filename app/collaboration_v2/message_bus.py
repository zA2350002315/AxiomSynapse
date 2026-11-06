"""
完整体多智能体协作 v2 - 消息总线
"""

import asyncio
import logging
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Set

from .types import CollabMessage, MessageType, SenderType

logger = logging.getLogger(__name__)


class MessageBus:
    """消息总线

    负责消息的接收、广播、持久化。
    所有 Agent 之间的通信都通过消息总线，不直接调用。
    """

    # 消息上限（防止内存泄漏）
    MAX_MESSAGES = 2000

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.messages: List[CollabMessage] = []
        self._msg_index: Dict[str, CollabMessage] = {}  # msg_id 索引
        self.subscribers: Set[Callable] = set()
        self._lock = asyncio.Lock()
        self._message_count = 0

    async def publish(
        self,
        content: str,
        sender_type: str,
        sender_id: str = "",
        sender_name: str = "",
        sender_avatar: str = "",
        sender_color: str = "",
        msg_type: str = MessageType.TEXT.value,
        metadata: Optional[Dict[str, Any]] = None,
        notify: bool = True,
    ) -> CollabMessage:
        """发布消息

        Args:
            content: 消息内容
            sender_type: 发送者类型 (agent/human/system)
            sender_id: 发送者ID
            sender_name: 发送者名称
            sender_avatar: 发送者头像
            sender_color: 发送者颜色
            msg_type: 消息类型
            metadata: 元数据

        Returns:
            创建的消息
        """
        msg_id = f"msg_{uuid.uuid4().hex[:12]}"
        message = CollabMessage(
            msg_id=msg_id,
            session_id=self.session_id,
            timestamp=time.time(),
            sender_type=sender_type,
            sender_id=sender_id,
            sender_name=sender_name,
            sender_avatar=sender_avatar,
            sender_color=sender_color,
            content=content,
            msg_type=msg_type,
            metadata=metadata or {},
        )

        async with self._lock:
            self.messages.append(message)
            self._msg_index[message.msg_id] = message
            self._message_count += 1

        logger.debug(
            f"[collab-v2] Message published: {msg_id} "
            f"from {sender_name} ({sender_type})"
        )

        # 并行广播给所有订阅者
        subscribers = list(self.subscribers) if notify else []
        if subscribers:
            async def _safe_call(sub, msg):
                try:
                    if asyncio.iscoroutinefunction(sub):
                        await sub(msg)
                    else:
                        sub(msg)
                except Exception as e:
                    logger.error(f"[collab-v2] Subscriber error: {e}")
            await asyncio.gather(*[_safe_call(sub, message) for sub in subscribers])

        return message

    def subscribe(self, callback: Callable) -> None:
        """订阅消息

        Args:
            callback: 消息回调函数
        """
        self.subscribers.add(callback)
        logger.debug(f"[collab-v2] Subscriber added: {callback.__name__ if hasattr(callback, '__name__') else 'unknown'}")

    def trim_persisted(self, saved_ids: Set[str]) -> None:
        """Only evict messages after their history snapshot was committed."""
        removable = self.messages[:-self.MAX_MESSAGES]
        removed_ids = {m.msg_id for m in removable if m.msg_id in saved_ids}
        self.messages = [m for m in self.messages if m.msg_id not in removed_ids]
        for msg_id in removed_ids:
            self._msg_index.pop(msg_id, None)

    def unsubscribe(self, callback: Callable) -> None:
        """取消订阅"""
        self.subscribers.discard(callback)

    def get_messages(
        self,
        limit: int = 50,
        offset: int = 0,
        msg_type: Optional[str] = None,
    ) -> List[CollabMessage]:
        """获取消息列表

        Args:
            limit: 最大消息数
            offset: 偏移量
            msg_type: 按类型过滤

        Returns:
            消息列表
        """
        messages = self.messages
        if msg_type:
            messages = [m for m in messages if m.msg_type == msg_type]
        return messages[offset:offset + limit]

    def get_message_by_id(self, msg_id: str) -> Optional[CollabMessage]:
        """根据 ID 获取消息（O(1) 索引查找）"""
        return self._msg_index.get(msg_id)

    def get_message_count(self) -> int:
        """获取消息总数"""
        return self._message_count

    def get_last_message(self) -> Optional[CollabMessage]:
        """获取最后一条消息"""
        return self.messages[-1] if self.messages else None

    def get_messages_since(self, timestamp: float) -> List[CollabMessage]:
        """获取指定时间之后的消息"""
        return [m for m in self.messages if m.timestamp > timestamp]

    def clear(self) -> None:
        """清空所有消息"""
        self.messages.clear()
        self._msg_index.clear()
        self._message_count = 0

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（用于持久化）"""
        return {
            "session_id": self.session_id,
            "messages": [m.to_dict() for m in self.messages],
            "message_count": self._message_count,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MessageBus":
        """从字典恢复"""
        bus = cls(session_id=data["session_id"])
        bus.messages = [CollabMessage(**m) for m in data.get("messages", [])]
        bus._msg_index = {message.msg_id: message for message in bus.messages}
        bus._message_count = data.get("message_count", len(bus.messages))
        return bus
