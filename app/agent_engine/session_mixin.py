"""session_mixin.py — 会话管理薄委派门面（实现位于 services/session.py）。"""
from __future__ import annotations

from typing import Any, List
from app.agent_engine.services.session import SessionService


def _sess(owner: Any) -> SessionService:
    svc = owner.__dict__.get("_session_service")
    if svc is None:
        svc = SessionService(owner)
        owner.__dict__["_session_service"] = svc
    return svc


class SessionMixin:
    @property
    def session_service(self) -> SessionService:
        return _sess(self)

    async def clear_session(self, thread_id: str) -> None:
        return await _sess(self).clear_session(thread_id)

    def _sanitize_messages(self, state):
        return _sess(self)._sanitize_messages(state)

    def _trim_history(self, state, max_turns=8):
        return _sess(self)._trim_history(state, max_turns)

    async def _compress_history(self, state, dropped):
        return await _sess(self)._compress_history(state, dropped)

    async def _maybe_compress_budget(self, state, msgs):
        return await _sess(self)._maybe_compress_budget(state, msgs)

    async def _restore_session(self, thread_id):
        return await _sess(self)._restore_session(thread_id)

    def list_rollback_points(self, thread_id: str) -> List[dict]:
        return _sess(self).list_rollback_points(thread_id)

    async def rollback_thread(self, thread_id: str, index: int) -> dict:
        return await _sess(self).rollback_thread(thread_id, index)

    def _prune_sessions(self, keep):
        return _sess(self)._prune_sessions(keep)

    def _persist_session(self, thread_id, state):
        return _sess(self)._persist_session(thread_id, state)
