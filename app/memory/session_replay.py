"""app/session_replay.py — 会话回放。

完整记录每轮的输入/输出/工具调用/耗时，可回放调试。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
import logging

logger = logging.getLogger(__name__)


@dataclass
class ToolCallRecord:
    """工具调用记录。"""
    tool_name: str
    arguments: Dict[str, Any]
    result: Optional[str] = None
    error: Optional[str] = None
    start_time: float = field(default_factory=time.time)
    end_time: Optional[float] = None
    status: str = "pending"  # pending/success/error

    @property
    def duration(self) -> float:
        """持续时间（秒）。"""
        if self.end_time:
            return self.end_time - self.start_time
        return 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "arguments": self.arguments,
            "result": self.result,
            "error": self.error,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "duration": self.duration,
            "status": self.status,
        }


@dataclass
class LLMCallRecord:
    """LLM 调用记录。"""
    model: str
    messages: List[Dict[str, Any]]
    response: Optional[str] = None
    error: Optional[str] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost: float = 0.0
    start_time: float = field(default_factory=time.time)
    end_time: Optional[float] = None
    status: str = "pending"

    @property
    def duration(self) -> float:
        if self.end_time:
            return self.end_time - self.start_time
        return 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model": self.model,
            "messages": self.messages,
            "response": self.response,
            "error": self.error,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost": self.cost,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "duration": self.duration,
            "status": self.status,
        }


@dataclass
class TurnRecord:
    """单轮对话记录。"""
    turn_id: str
    user_input: str
    assistant_output: Optional[str] = None
    error: Optional[str] = None
    tool_calls: List[ToolCallRecord] = field(default_factory=list)
    llm_calls: List[LLMCallRecord] = field(default_factory=list)
    start_time: float = field(default_factory=time.time)
    end_time: Optional[float] = None
    status: str = "pending"

    @property
    def duration(self) -> float:
        if self.end_time:
            return self.end_time - self.start_time
        return 0.0

    @property
    def total_tokens(self) -> int:
        return sum(call.total_tokens for call in self.llm_calls)

    @property
    def total_cost(self) -> float:
        return sum(call.cost for call in self.llm_calls)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "user_input": self.user_input,
            "assistant_output": self.assistant_output,
            "error": self.error,
            "tool_calls": [tc.to_dict() for tc in self.tool_calls],
            "llm_calls": [lc.to_dict() for lc in self.llm_calls],
            "start_time": self.start_time,
            "end_time": self.end_time,
            "duration": self.duration,
            "total_tokens": self.total_tokens,
            "total_cost": self.total_cost,
            "status": self.status,
        }


@dataclass
class SessionRecord:
    """会话记录。"""
    session_id: str
    turns: List[TurnRecord] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    @property
    def turn_count(self) -> int:
        return len(self.turns)

    @property
    def total_duration(self) -> float:
        return sum(t["duration"] if isinstance(t, dict) else t.duration for t in self.turns)

    @property
    def total_tokens(self) -> int:
        return sum(t["total_tokens"] if isinstance(t, dict) else t.total_tokens for t in self.turns)

    @property
    def total_cost(self) -> float:
        return sum(t["total_cost"] if isinstance(t, dict) else t.total_cost for t in self.turns)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "turns": [t if isinstance(t, dict) else t.to_dict() for t in self.turns],
            "metadata": self.metadata,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "turn_count": self.turn_count,
            "total_duration": self.total_duration,
            "total_tokens": self.total_tokens,
            "total_cost": self.total_cost,
        }


# ============================================================================
# 会话回放管理器
# ============================================================================

class SessionReplayManager:
    """会话回放管理器。

    记录和回放会话，支持导出为 JSON。
    """

    def __init__(self, storage_dir: Optional[str] = None):
        """初始化会话回放管理器。

        Args:
            storage_dir: 存储目录（None=只在内存中存储）
        """
        self.storage_dir = Path(storage_dir) if storage_dir else None
        self._sessions: Dict[str, SessionRecord] = {}
        self._current_turn: Optional[TurnRecord] = None

        if self.storage_dir:
            self.storage_dir.mkdir(parents=True, exist_ok=True)

    def start_session(self, session_id: str, metadata: Optional[Dict[str, Any]] = None) -> SessionRecord:
        """开始一个新会话。

        Args:
            session_id: 会话 ID
            metadata: 元数据

        Returns:
            会话记录
        """
        session = SessionRecord(
            session_id=session_id,
            metadata=metadata or {},
        )
        self._sessions[session_id] = session
        return session

    def start_turn(self, session_id: str, user_input: str) -> TurnRecord:
        """开始一轮对话。

        Args:
            session_id: 会话 ID
            user_input: 用户输入

        Returns:
            轮次记录
        """
        session = self._sessions.get(session_id)
        if session is None:
            session = self.start_session(session_id)

        turn = TurnRecord(
            turn_id=f"{session_id}_{len(session.turns) + 1}",
            user_input=user_input,
        )
        session.turns.append(turn)
        self._current_turn = turn
        return turn

    def end_turn(
        self,
        session_id: str,
        assistant_output: Optional[str] = None,
        error: Optional[str] = None,
    ) -> TurnRecord:
        """结束一轮对话。

        Args:
            session_id: 会话 ID
            assistant_output: 助手输出
            error: 错误信息

        Returns:
            轮次记录
        """
        turn = self._current_turn
        if turn is None:
            session = self._sessions.get(session_id)
            if session and session.turns:
                turn = session.turns[-1]

        if turn:
            turn.assistant_output = assistant_output
            turn.error = error
            turn.end_time = time.time()
            turn.status = "error" if error else "success"

        session = self._sessions.get(session_id)
        if session:
            session.updated_at = time.time()
            self._save_session(session)

        self._current_turn = None
        return turn

    def record_tool_call(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        result: Optional[str] = None,
        error: Optional[str] = None,
    ) -> ToolCallRecord:
        """记录工具调用。

        Args:
            tool_name: 工具名称
            arguments: 参数
            result: 结果
            error: 错误

        Returns:
            工具调用记录
        """
        tool_call = ToolCallRecord(
            tool_name=tool_name,
            arguments=arguments,
            result=result,
            error=error,
        )
        tool_call.end_time = time.time()
        tool_call.status = "error" if error else "success"

        if self._current_turn:
            self._current_turn.tool_calls.append(tool_call)

        return tool_call

    def record_llm_call(
        self,
        model: str,
        messages: List[Dict[str, Any]],
        response: Optional[str] = None,
        error: Optional[str] = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost: float = 0.0,
    ) -> LLMCallRecord:
        """记录 LLM 调用。

        Args:
            model: 模型名称
            messages: 消息列表
            response: 响应
            error: 错误
            prompt_tokens: 提示 token 数
            completion_tokens: 完成 token 数
            cost: 成本

        Returns:
            LLM 调用记录
        """
        llm_call = LLMCallRecord(
            model=model,
            messages=messages,
            response=response,
            error=error,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            cost=cost,
        )
        llm_call.end_time = time.time()
        llm_call.status = "error" if error else "success"

        if self._current_turn:
            self._current_turn.llm_calls.append(llm_call)

        return llm_call

    def get_session(self, session_id: str) -> Optional[SessionRecord]:
        """获取会话记录。

        Args:
            session_id: 会话 ID

        Returns:
            会话记录
        """
        if session_id in self._sessions:
            return self._sessions[session_id]

        # 尝试从文件加载
        if self.storage_dir:
            file_path = self.storage_dir / f"{session_id}.json"
            if file_path.exists():
                try:
                    data = json.loads(file_path.read_text(encoding="utf-8"))
                    session = SessionRecord(
                        session_id=data["session_id"],
                        metadata=data.get("metadata", {}),
                        created_at=data.get("created_at", time.time()),
                        updated_at=data.get("updated_at", time.time()),
                    )
                    # 直接存原始 dict（不重建嵌套对象，避免构造异常被静默吞掉）
                    # to_dict() 会自动处理 dict vs 对象
                    session.turns = data.get("turns", [])
                    self._sessions[session_id] = session
                    return session
                except Exception as _e:
                    logger.info(f"[replay] load session {session_id} failed: {_e}")

        return None

    def list_sessions(self) -> List[str]:
        """列出所有会话 ID。"""
        sessions = set(self._sessions.keys())

        if self.storage_dir:
            for file_path in self.storage_dir.glob("*.json"):
                sessions.add(file_path.stem)

        return sorted(sessions)

    def delete_session(self, session_id: str) -> bool:
        """删除会话记录。

        Args:
            session_id: 会话 ID

        Returns:
            是否删除成功
        """
        deleted = False

        # 从内存中删除
        if session_id in self._sessions:
            del self._sessions[session_id]
            deleted = True

        # 从文件中删除
        if self.storage_dir:
            file_path = self.storage_dir / f"{session_id}.json"
            if file_path.exists():
                try:
                    file_path.unlink()
                    deleted = True
                except Exception as e:
                        logger.warning("操作失败: %s", e)

        return deleted

    def cleanup_old_sessions(self, days: int = 30) -> int:
        """清理 N 天前的会话记录。

        Args:
            days: 保留天数

        Returns:
            删除的会话数
        """
        cutoff = time.time() - days * 86400
        deleted = 0

        if self.storage_dir:
            for file_path in self.storage_dir.glob("*.json"):
                try:
                    if file_path.stat().st_mtime < cutoff:
                        file_path.unlink()
                        deleted += 1
                except Exception as e:
                        logger.warning("操作失败: %s", e)

        return deleted

    def export_session(self, session_id: str, output_path: Optional[str] = None) -> str:
        """导出会话记录为 JSON 文件。

        Args:
            session_id: 会话 ID
            output_path: 输出路径（None=使用默认路径）

        Returns:
            输出文件路径
        """
        session = self.get_session(session_id)
        if session is None:
            raise ValueError(f"会话不存在: {session_id}")

        if output_path is None:
            if self.storage_dir:
                output_path = str(self.storage_dir / f"{session_id}_export.json")
            else:
                output_path = f"{session_id}_export.json"

        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(session.to_dict(), f, ensure_ascii=False, indent=2)

        return output_path

    def _save_session(self, session: SessionRecord) -> None:
        """保存会话到文件。"""
        if self.storage_dir is None:
            return

        try:
            file_path = self.storage_dir / f"{session.session_id}.json"
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(session.to_dict(), f, ensure_ascii=False, indent=2)
        except Exception as exc:
            logging.getLogger("synapse_agent.replay").warning(f"保存会话失败: {exc}")


# ============================================================================
# 全局会话回放管理器实例
# ============================================================================

_replay_manager: Optional[SessionReplayManager] = None


def get_replay_manager(storage_dir: Optional[str] = None) -> SessionReplayManager:
    """获取全局会话回放管理器实例。

    Args:
        storage_dir: 存储目录

    Returns:
        会话回放管理器
    """
    global _replay_manager
    if _replay_manager is None:
        _replay_manager = SessionReplayManager(storage_dir=storage_dir)
    return _replay_manager
