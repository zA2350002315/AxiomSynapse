"""SessionService — 会话清理、历史压缩、恢复持久化与状态回滚服务。"""
from __future__ import annotations

import asyncio
from typing import Any, List

from synapse_agent import SynapseError
from app.memory import session_io


class SessionService:
    """显式组合的会话生命周期与回滚服务（依赖注入 agent）。"""

    def __init__(self, agent: Any) -> None:
        self._agent = agent

    async def clear_session(self, thread_id: str) -> None:
        _agent = self._agent
        async with _agent._lock_for(thread_id):
            # 已安排的后台落盘必须结束，否则删除后旧检查点可能重新出现。
            await asyncio.gather(*_agent._session_saves.get(thread_id, ()), return_exceptions=True)
            await _agent.saver.delete(thread_id)
            await _agent._step_saver.delete(thread_id)
            from app.memory import session_checkpoint
            session_checkpoint.get_store().delete(thread_id)
            session_checkpoint.unregister_active_session(thread_id)
            for name in ("sessions", "_thread_apps", "_rollback_history", "_tool_stop_locks", "_group_failures", "_cmd_fail_windows"):
                getattr(_agent, name, {}).pop(thread_id, None)

    def _sanitize_messages(self, state):
        _agent = self._agent
        return session_io.sanitize_messages(state)

    def _trim_history(self, state, max_turns=8):
        # max_turns 为兼容旧调用保留，新实现用固定锚；传参忽略
        _agent = self._agent
        return session_io.trim_history(state)

    async def _compress_history(self, state, dropped):
        _agent = self._agent
        return await session_io.compress_history(_agent, state, dropped)

    async def _maybe_compress_budget(self, state, msgs):
        _agent = self._agent
        return await session_io.maybe_compress_budget(_agent, state, msgs)

    async def _restore_session(self, thread_id):
        _agent = self._agent
        return await session_io.restore_session(_agent, thread_id)

    def list_rollback_points(self, thread_id: str) -> List[dict]:
        """列出某 thread 可用的回退点（按节点执行先后，index 自增）。

        每个回退点 = 该节点执行结束后的完整状态快照元信息（不含 state 本体，避免大对象传输）。
        """
        _agent = self._agent
        hist = _agent._rollback_history.get(thread_id) or []
        return [
            {"index": i, "node": e["node"], "step_count": e["step_count"],
             "ts": e["ts"], "preview": e["preview"]}
            for i, e in enumerate(hist)
        ]

    async def rollback_thread(self, thread_id: str, index: int) -> dict:
        """回退到指定 index 的快照：还原该节点结束时的完整状态，并截断其后历史。

        还原后状态写回 SQLite saver，下一轮 /api/chat 的 restore_session 即加载回退点，
        实现「用户反悔 / 撤回到上一节点」语义。返回回退后的回退点元信息。
        """
        _agent = self._agent
        lock = _agent._lock_for(thread_id)
        if lock.locked() or getattr(lock, "_waiters", None):
            raise BlockingIOError("会话仍在执行，请先停止后再回退")
        async with lock:
            # 旧后台保存必须先结束，避免在回退写入之后覆盖它。
            await asyncio.gather(*_agent._session_saves.get(thread_id, ()), return_exceptions=True)
            hist = _agent._rollback_history.get(thread_id)
            if not hist:
                raise SynapseError(f"thread '{thread_id}' 暂无回退点（需先跑过至少一个节点）")
            if index < 0 or index >= len(hist):
                raise SynapseError(f"index 越界：合法范围 0~{len(hist) - 1}，收到 {index}")
            snap = hist[index]["state"].model_copy(deep=True)
            # 写回持久 checkpoint：下一轮恢复即落到该回退点（in-memory _step_saver 由 run 期间重写，无需动）。
            await _agent.saver.save(thread_id, snap)
            # 截断尾部：回退点之后的历史已失效
            _agent._rollback_history[thread_id] = hist[:index + 1]
            e = hist[index]
            # 清掉内存里的旧活动会话，强制下一轮从 saver 重新加载回退点
            _agent.sessions.pop(thread_id, None)
            return {
                "rolled_back_to": index,
                "node": e["node"],
                "step_count": e["step_count"],
                "ts": e["ts"],
                "preview": e["preview"],
                "remaining_points": len(_agent._rollback_history[thread_id]),
            }

    def _prune_sessions(self, keep):
        _agent = self._agent
        return session_io.prune_sessions(_agent, keep)

    def _persist_session(self, thread_id, state):
        _agent = self._agent
        return session_io.persist_session(_agent, thread_id, state)
