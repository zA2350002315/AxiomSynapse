"""
完整体多智能体协作 v2 - Agent 独立记忆管理
"""

import time
from typing import Any, Dict, List, Optional

from .types import CollabMessage


class AgentMemory:
    """Agent 独立记忆

    每个 Agent 维护自己的记忆，不与其他 Agent 共享。
    - 工作记忆：当前对话上下文，直接传给 LLM
    - 短期记忆：本次会话所有消息，用于回溯
    - 摘要记忆：旧消息压缩后的摘要
    - 关键事实：Agent 认为重要的信息点
    """

    def __init__(
        self,
        agent_id: str,
        working_memory_limit: int = 20,
        enable_summary: bool = True,
    ):
        self.agent_id = agent_id
        self.working_memory_limit = working_memory_limit
        self.enable_summary = enable_summary

        # 工作记忆（当前对话上下文，直接传给 LLM）
        self.working_memory: List[Dict[str, Any]] = []

        # 短期记忆（本次会话所有消息）
        self.short_term_memory: List[CollabMessage] = []

        # 摘要记忆（旧消息压缩后的摘要）
        self.summary_memory: str = ""

        # 关键事实（Agent 认为重要的信息点）
        self.key_facts: List[str] = []

        # 长期记忆（跨会话持久化，暂用列表，未来可用向量数据库）
        self.long_term_memory: List[Dict[str, Any]] = []

    # 短期记忆上限（防止内存泄漏）
    MAX_SHORT_TERM = 1000

    def add_message(self, message: CollabMessage) -> None:
        """添加消息到记忆

        Args:
            message: 协作消息
        """
        # 添加到短期记忆（有上限，超过后移除最旧的）
        self.short_term_memory.append(message)
        if len(self.short_term_memory) > self.MAX_SHORT_TERM:
            self.short_term_memory = self.short_term_memory[-self.MAX_SHORT_TERM:]

        # 转换为 LLM 格式
        llm_message = self._to_llm_message(message)

        # 添加到工作记忆
        if len(self.working_memory) < self.working_memory_limit:
            self.working_memory.append(llm_message)
        else:
            # 工作记忆已满，压缩
            if self.enable_summary:
                self._compress_working_memory()
            else:
                # 不启用摘要时，直接移除最旧的消息
                self.working_memory.pop(0)
            self.working_memory.append(llm_message)

        # 提取关键事实（简单实现：系统消息和工具结果中的关键信息）
        self._extract_key_facts(message)

    def _to_llm_message(self, message: CollabMessage) -> Dict[str, Any]:
        """将协作消息转换为 LLM 消息格式"""
        if message.sender_type == "human":
            role = "user"
            content = message.content
        elif message.sender_type == "system":
            # 系统消息转换为 user 角色（避免多个 system 消息导致 LLM 报错）
            role = "user"
            content = f"[系统通知] {message.content}"
        elif message.sender_type == "agent":
            # Agent 消息转换为 user 角色（因为是其他 Agent 说的话）
            role = "user"
            sender_label = f"{message.sender_avatar} {message.sender_name}"
            content = f"[{sender_label}] {message.content}"
        else:
            role = "user"
            content = message.content

        # 工具调用消息
        if message.msg_type == "tool_call":
            tool_info = message.metadata.get("tool_call", {})
            content = f"[工具调用] {tool_info.get('tool_name', 'unknown')}({tool_info.get('tool_args', {})})"
        elif message.msg_type == "tool_result":
            result_info = message.metadata.get("tool_result", {})
            result_str = str(result_info.get("result", ""))[:500]  # 截断
            content = f"[工具结果] {result_str}"

        return {"role": role, "content": content}

    def _compress_working_memory(self) -> None:
        """压缩工作记忆：把旧消息压缩成摘要"""
        # 取前一半消息
        half = len(self.working_memory) // 2
        old_messages = self.working_memory[:half]

        # 生成简单摘要（不调用 LLM，直接提取关键信息）
        summary_parts = []
        for msg in old_messages:
            content = msg.get("content", "")
            if len(content) > 100:
                content = content[:100] + "..."
            summary_parts.append(f"- {msg.get('role', 'user')}: {content}")

        new_summary = "\n".join(summary_parts)

        # 更新摘要记忆
        if self.summary_memory:
            self.summary_memory = self.summary_memory + "\n" + new_summary
        else:
            self.summary_memory = new_summary

        # 保留后一半消息 + 摘要
        remaining = self.working_memory[half:]
        if self.summary_memory:
            summary_msg = {
                "role": "user",
                "content": f"[历史对话摘要]\n{self.summary_memory}",
            }
            self.working_memory = [summary_msg] + remaining
        else:
            self.working_memory = remaining

    def _extract_key_facts(self, message: CollabMessage) -> None:
        """提取关键事实（简单实现，带去重）"""
        # 系统消息中的关键信息
        if message.sender_type == "system" and "任务" in message.content:
            if len(message.content) < 200:
                fact = message.content[:200]
                if fact not in self.key_facts and len(self.key_facts) < 50:
                    self.key_facts.append(fact)

        # 工具结果中的关键数据
        if message.msg_type == "tool_result":
            result_info = message.metadata.get("tool_result", {})
            if result_info.get("success"):
                result_str = str(result_info.get("result", ""))[:150]
                fact = f"[工具结果] {result_str}"
                if result_str and fact not in self.key_facts and len(self.key_facts) < 50:
                    self.key_facts.append(fact)

    def get_context(self, include_system_prompt: bool = True) -> List[Dict[str, Any]]:
        """获取当前上下文（传给 LLM）

        Args:
            include_system_prompt: 是否包含系统提示词（由 Agent 实例添加）

        Returns:
            LLM 消息列表
        """
        return list(self.working_memory)

    def get_short_term_memory(self, limit: int = 50) -> List[CollabMessage]:
        """获取短期记忆"""
        return self.short_term_memory[-limit:]

    def get_key_facts(self) -> List[str]:
        """获取关键事实"""
        return list(self.key_facts)

    def retrieve_long_term(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """从长期记忆检索相关信息（简单实现，未来可用向量检索）"""
        # 简单关键词匹配
        results = []
        query_words = set(query.lower().split())
        for item in self.long_term_memory:
            item_text = str(item.get("content", "")).lower()
            score = len(query_words & set(item_text.split()))
            if score > 0:
                results.append((score, item))
        results.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in results[:top_k]]

    def add_long_term(self, content: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        """添加长期记忆"""
        self.long_term_memory.append({
            "content": content,
            "metadata": metadata or {},
            "timestamp": time.time(),
        })

    def get_message_count(self) -> int:
        """获取消息总数"""
        return len(self.short_term_memory)

    def clear(self) -> None:
        """清空记忆"""
        self.working_memory.clear()
        self.short_term_memory.clear()
        self.summary_memory = ""
        self.key_facts.clear()

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（用于持久化）"""
        return {
            "agent_id": self.agent_id,
            "working_memory": self.working_memory,
            "short_term_memory": [m.to_dict() for m in self.short_term_memory],
            "summary_memory": self.summary_memory,
            "key_facts": self.key_facts,
            "long_term_memory": self.long_term_memory,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AgentMemory":
        """从字典恢复"""
        memory = cls(agent_id=data["agent_id"])
        memory.working_memory = data.get("working_memory", [])
        memory.short_term_memory = [
            CollabMessage(**m) for m in data.get("short_term_memory", [])
        ]
        memory.summary_memory = data.get("summary_memory", "")
        memory.key_facts = data.get("key_facts", [])
        memory.long_term_memory = data.get("long_term_memory", [])
        return memory
