"""session_mixin.py — 会话管理、历史压缩、回滚相关方法。

从 agent_engine.py 拆分，包含 9 个方法：
- 消息清理/历史裁剪/历史压缩
- 会话恢复/持久化/清理
- 状态回滚（列出回退点/回退到指定快照）
"""
from __future__ import annotations

import asyncio
from typing import Any, List

from synapse_agent import SynapseError
from app import session_io


class SessionMixin:
    """会话管理相关方法的 mixin 类。

    与 ToolAgent 主类组合使用，通过 self 访问主类的所有属性和方法。
    """

    async def clear_session(self, thread_id: str) -> None:
        async with self._lock_for(thread_id):
            # 已安排的后台落盘必须结束，否则删除后旧检查点可能重新出现。
            await asyncio.gather(*self._session_saves.get(thread_id, ()), return_exceptions=True)
            await self.saver.delete(thread_id)
            await self._step_saver.delete(thread_id)
            from app import session_checkpoint
            session_checkpoint.get_store().delete(thread_id)
            session_checkpoint.unregister_active_session(thread_id)
            for name in ("sessions", "_thread_apps", "_rollback_history", "_tool_stop_locks", "_group_failures", "_cmd_fail_windows"):
                getattr(self, name, {}).pop(thread_id, None)

    # 保留以兼容测试与脚本中 ``agent._trim_history()`` 等调用（行为等价，转调 session_io.xxx）。
    def _sanitize_messages(self, state):
        return session_io.sanitize_messages(state)

    def _trim_history(self, state, max_turns=8):
        # max_turns 为兼容旧调用保留，新实现用固定锚；传参忽略
        return session_io.trim_history(state)

    async def _compress_history(self, state, dropped):
        return await session_io.compress_history(self, state, dropped)

    async def _maybe_compress_budget(self, state, msgs):
        return await session_io.maybe_compress_budget(self, state, msgs)

    async def _restore_session(self, thread_id):
        return await session_io.restore_session(self, thread_id)

    # ---------- 状态回滚（用户反悔类场景，2026-09-04）----------

    def list_rollback_points(self, thread_id: str) -> List[dict]:
        """列出某 thread 可用的回退点（按节点执行先后，index 自增）。

        每个回退点 = 该节点执行结束后的完整状态快照元信息（不含 state 本体，避免大对象传输）。
        """
        hist = self._rollback_history.get(thread_id) or []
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
        lock = self._lock_for(thread_id)
        if lock.locked() or getattr(lock, "_waiters", None):
            raise BlockingIOError("会话仍在执行，请先停止后再回退")
        async with lock:
            # 旧后台保存必须先结束，避免在回退写入之后覆盖它。
            await asyncio.gather(*self._session_saves.get(thread_id, ()), return_exceptions=True)
            hist = self._rollback_history.get(thread_id)
            if not hist:
                raise SynapseError(f"thread '{thread_id}' 暂无回退点（需先跑过至少一个节点）")
            if index < 0 or index >= len(hist):
                raise SynapseError(f"index 越界：合法范围 0~{len(hist) - 1}，收到 {index}")
            snap = hist[index]["state"].model_copy(deep=True)
            # 写回持久 checkpoint：下一轮恢复即落到该回退点（in-memory _step_saver 由 run 期间重写，无需动）。
            await self.saver.save(thread_id, snap)
            # 截断尾部：回退点之后的历史已失效
            self._rollback_history[thread_id] = hist[:index + 1]
            e = hist[index]
            # 清掉内存里的旧活动会话，强制下一轮从 saver 重新加载回退点
            self.sessions.pop(thread_id, None)
            return {
                "rolled_back_to": index,
                "node": e["node"],
                "step_count": e["step_count"],
                "ts": e["ts"],
                "preview": e["preview"],
                "remaining_points": len(self._rollback_history[thread_id]),
            }

    def _prune_sessions(self, keep):
        return session_io.prune_sessions(self, keep)

    def _persist_session(self, thread_id, state):
        return session_io.persist_session(self, thread_id, state)
