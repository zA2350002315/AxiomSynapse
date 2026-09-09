"""
完整体多智能体协作 v2 - 发言调度器
"""

import asyncio
import logging
import time
from typing import Dict, List, Optional

from .types import SpeechPriority, SpeechRequest

logger = logging.getLogger(__name__)


class SpeechScheduler:
    """发言调度器

    决定哪个 Agent 在什么时候发言。
    - 优先级队列：被@的 > 直接相关的 > 有增量信息的 > 想补充的
    - 冷却时间：防止某个 Agent 连续发言

    注意：发言锁（acquire_speech_lock / release_speech_lock / _speech_lock）
    是 v1 串行模式的遗留代码。v2 并行模式（session.py 的 _speech_loop）
    不使用发言锁，而是直接并行执行所有待发言 Agent。
    这些方法保留仅为 API 兼容性，新代码不应使用。
    """

    def __init__(self):
        self._speech_lock = asyncio.Lock()
        self._waiting_queue: List[SpeechRequest] = []
        self._current_speaker: Optional[str] = None
        self._last_speech_time: Dict[str, float] = {}
        self._speech_cooldown: float = 3.0  # 默认冷却时间3秒
        self._total_speeches: int = 0
        self._condition = asyncio.Condition()  # 用于通知发言循环

    async def request_speech(
        self,
        agent_id: str,
        priority: int = SpeechPriority.WANT_TO_ADD,
    ) -> bool:
        """申请发言

        Args:
            agent_id: Agent ID
            priority: 优先级

        Returns:
            是否成功加入队列
        """
        # 检查是否已经在队列中
        for req in self._waiting_queue:
            if req.agent_id == agent_id:
                # 更新优先级（取较高的）
                if priority > req.priority:
                    req.priority = priority
                return True

        # 加入队列
        request = SpeechRequest(
            agent_id=agent_id,
            priority=priority,
            request_time=time.time(),
        )
        self._waiting_queue.append(request)

        # 按优先级排序（优先级高的在前，同优先级按申请时间）
        self._waiting_queue.sort(key=lambda x: (-x.priority, x.request_time))

        logger.debug(
            f"[collab-v2] Agent {agent_id} requested speech "
            f"(priority={priority}, queue_size={len(self._waiting_queue)})"
        )
        # 通知发言循环有新的待发言请求
        async with self._condition:
            self._condition.notify_all()
        return True

    async def acquire_speech_lock(self, agent_id: str) -> bool:
        """获取发言锁

        Args:
            agent_id: Agent ID

        Returns:
            是否成功获取锁
        """
        # 检查是否在队列最前面
        if not self._waiting_queue or self._waiting_queue[0].agent_id != agent_id:
            return False

        # 检查冷却时间（在实际发言时检查）
        last_time = self._last_speech_time.get(agent_id, 0)
        if time.time() - last_time < self._speech_cooldown:
            logger.debug(f"[collab-v2] Agent {agent_id} in cooldown, wait")
            return False

        # 尝试获取锁
        acquired = self._speech_lock.locked()
        if acquired:
            return False

        await self._speech_lock.acquire()
        self._current_speaker = agent_id
        self._last_speech_time[agent_id] = time.time()
        self._total_speeches += 1

        # 从队列中移除
        self._waiting_queue.pop(0)

        logger.debug(
            f"[collab-v2] Agent {agent_id} acquired speech lock "
            f"(total_speeches={self._total_speeches})"
        )
        return True

    async def release_speech_lock(self, agent_id: str) -> None:
        """释放发言锁

        Args:
            agent_id: Agent ID
        """
        if self._current_speaker == agent_id:
            self._current_speaker = None
            if self._speech_lock.locked():
                self._speech_lock.release()
            logger.debug(f"[collab-v2] Agent {agent_id} released speech lock")
            # 通知发言循环锁已释放
            async with self._condition:
                self._condition.notify_all()

    async def wait_for_speech_opportunity(self, timeout: float = 1.0) -> bool:
        """等待发言机会（有新请求或锁释放）

        Returns:
            True 表示被通知，False 表示超时
        """
        try:
            async with self._condition:
                await asyncio.wait_for(self._condition.wait(), timeout=timeout)
                return True
        except asyncio.TimeoutError:
            return False

    def get_current_speaker(self) -> Optional[str]:
        """获取当前发言者"""
        return self._current_speaker

    def get_waiting_queue(self) -> List[SpeechRequest]:
        """获取待发言队列"""
        return list(self._waiting_queue)

    def get_waiting_count(self) -> int:
        """获取待发言人数"""
        return len(self._waiting_queue)

    def get_total_speeches(self) -> int:
        """获取总发言次数"""
        return self._total_speeches

    def increment_total_speeches(self) -> None:
        """增加总发言次数（公共方法，避免外部直接访问私有属性）"""
        self._total_speeches += 1

    def is_speaking(self) -> bool:
        """是否有人正在发言"""
        return self._current_speaker is not None

    def cancel_request(self, agent_id: str) -> None:
        """取消发言请求"""
        self._waiting_queue = [
            req for req in self._waiting_queue if req.agent_id != agent_id
        ]

    def set_cooldown(self, cooldown: float) -> None:
        """设置发言冷却时间"""
        self._speech_cooldown = cooldown

    def get_cooldown(self) -> float:
        """获取发言冷却时间"""
        return self._speech_cooldown

    def reset(self) -> None:
        """重置调度器"""
        self._waiting_queue.clear()
        self._current_speaker = None
        self._last_speech_time.clear()
        self._total_speeches = 0
        if self._speech_lock.locked():
            self._speech_lock.release()

    def to_dict(self) -> dict:
        """转换为字典"""
        return {
            "current_speaker": self._current_speaker,
            "waiting_queue": [
                {"agent_id": r.agent_id, "priority": r.priority}
                for r in self._waiting_queue
            ],
            "total_speeches": self._total_speeches,
            "cooldown": self._speech_cooldown,
        }
