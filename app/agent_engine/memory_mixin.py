"""memory_mixin.py — 记忆管理薄委派门面（实现位于 services/memory.py）。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from app.agent_engine.services.memory import MemoryService, logger  # noqa: F401


def _mem(owner: Any) -> MemoryService:
    svc = owner.__dict__.get("_memory_service")
    if svc is None:
        svc = MemoryService(owner)
        owner.__dict__["_memory_service"] = svc
    return svc


class MemoryMixin:
    _CONV_DISTILL_TRIGGER = MemoryService._CONV_DISTILL_TRIGGER
    _CONV_DISTILL_PROMPT = MemoryService._CONV_DISTILL_PROMPT
    _DISTILL_PROMPT = MemoryService._DISTILL_PROMPT
    _BRIEF_PROMPT = MemoryService._BRIEF_PROMPT

    @property
    def memory_service(self) -> MemoryService:
        return _mem(self)

    def _autosave_long_task(self, thread_id: str, state: SynapseState) -> None:
        return _mem(self)._autosave_long_task(thread_id, state)

    @staticmethod
    def _distill_log(msg: str) -> None:
        return MemoryService._distill_log(msg)

    async def _maybe_distill_conversation(self, thread_id: str, user_text: str, reply: str) -> None:
        return await _mem(self)._maybe_distill_conversation(thread_id, user_text, reply)

    async def _distill_memories(self) -> None:
        return await _mem(self)._distill_memories()

    async def _regen_brief_doc(self) -> str:
        return await _mem(self)._regen_brief_doc()
