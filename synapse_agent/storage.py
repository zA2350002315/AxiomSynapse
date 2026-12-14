"""AxiomSynapse · 持久化接口抽象（依赖倒置落点）。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple, runtime_checkable

@runtime_checkable
class BaseMemoryStore(Protocol):
    """Agent 引擎所需的长期记忆接口子集（依赖倒置：引擎只依赖此抽象）。"""

    def add(self, kind: str, content: str, importance: int = 3,
            source: str = "agent", mood: Optional[str] = None) -> int: ...

    def search(self, query: str, k: int = 5,
               sources: Optional[Sequence[str]] = None,
               kinds: Optional[Sequence[str]] = None,
               include_retracted: bool = False) -> List[Dict[str, Any]]: ...

    def all(self) -> List[Dict[str, Any]]: ...

    def consolidate(self, max_idle_days: float = 30.0) -> Dict[str, int]: ...

    def feedback(self, mem_id: int, delta: float = 1.0) -> Optional[float]: ...

@runtime_checkable
class BaseTranscriptStore(Protocol):
    """会话原文存档接口：日志写入 + 全文检索（供压缩兜底/跨会话召回）。"""

    def log_messages(self, thread_id: str, messages: Sequence[Dict[str, Any]]) -> int: ...

    def search_transcripts(self, query: str, k: int = 5,
                           roles: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]: ...

BASE_STORAGE_PROTOCOLS: Tuple[type, ...] = (
    BaseMemoryStore,
    BaseTranscriptStore,
)