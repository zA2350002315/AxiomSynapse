"""SynapseAgent · 持久化适配器：Memory / SQLite / Redis CheckpointSaver。
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import (
    Any,
    Dict,
    List,
    Optional,
)

from pydantic import BaseModel

from .core import SynapseError, SynapseState
class BaseCheckpointSaver(ABC):
    """状态快照抽象接口：按 thread_id 序列化/读取 SynapseState。"""

    @abstractmethod
    async def save(self, thread_id: str, state: SynapseState) -> None:
        """保存状态快照。"""

    @abstractmethod
    async def load(self, thread_id: str) -> Optional[SynapseState]:
        """读取状态快照；不存在返回 None。"""

    @abstractmethod
    async def delete(self, thread_id: str) -> None:
        """删除状态快照。"""

    @abstractmethod
    async def list_threads(self) -> List[str]:
        """列出全部 thread_id。"""


class MemoryCheckpointSaver(BaseCheckpointSaver):
    """内存级实现：进程内 dict 存储（深拷贝，防止外部引用污染）。"""

    def __init__(self) -> None:
        self._store: Dict[str, SynapseState] = {}

    async def save(self, thread_id: str, state: SynapseState) -> None:
        self._store[thread_id] = state.model_copy(deep=True)

    async def load(self, thread_id: str) -> Optional[SynapseState]:
        snap = self._store.get(thread_id)
        return snap.model_copy(deep=True) if snap is not None else None

    async def delete(self, thread_id: str) -> None:
        self._store.pop(thread_id, None)

    async def list_threads(self) -> List[str]:
        return list(self._store)


class SQLiteCheckpointSaver(BaseCheckpointSaver):
    """SQLite 级实现（标准库 sqlite3）：state 以 JSON 序列化落盘。

    线程安全：``sqlite3.connect(..., check_same_thread=False)`` + 写锁。
    """

    def __init__(self, db_path: str = "synapse_checkpoints.db") -> None:
        self._db_path = db_path
        self._lock = asyncio.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS checkpoints ("
            "thread_id TEXT PRIMARY KEY, state_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        self._conn.commit()

    async def save(self, thread_id: str, state: SynapseState) -> None:
        payload = state.model_dump_json()
        # updated_at 语义修正：此前误存 state.step_count（int），列名与内容不符
        updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        async with self._lock:
            await asyncio.to_thread(
                self._conn.execute,
                "INSERT OR REPLACE INTO checkpoints (thread_id, state_json, updated_at) VALUES (?, ?, ?)",
                (thread_id, payload, updated_at),
            )
            await asyncio.to_thread(self._conn.commit)

    async def load(self, thread_id: str) -> Optional[SynapseState]:
        async with self._lock:
            row = await asyncio.to_thread(
                self._conn.execute,
                "SELECT state_json FROM checkpoints WHERE thread_id = ?",
                (thread_id,),
            )
            result = row.fetchone()
        if result is None:
            return None
        return SynapseState.model_validate_json(result[0])

    async def delete(self, thread_id: str) -> None:
        async with self._lock:
            await asyncio.to_thread(
                self._conn.execute, "DELETE FROM checkpoints WHERE thread_id = ?", (thread_id,)
            )
            await asyncio.to_thread(self._conn.commit)

    async def list_threads(self) -> List[str]:
        async with self._lock:
            row = await asyncio.to_thread(self._conn.execute, "SELECT thread_id FROM checkpoints")
            return [r[0] for r in row.fetchall()]

    def close(self) -> None:
        self._conn.close()


class RedisCheckpointSaver(BaseCheckpointSaver):
    """Redis 级 Checkpoint（redis-py 惰性导入；未安装时构造即报错，零依赖原则下按需启用）。

    用法::

        saver = RedisCheckpointSaver(url="redis://127.0.0.1:6379/0")   # 需 pip install redis
    """

    def __init__(self, url: str = "redis://127.0.0.1:6379/0", key_prefix: str = "synapse:ckpt:") -> None:
        try:
            import redis  # type: ignore
        except ImportError as exc:
            raise SynapseError("RedisCheckpointSaver 需要 redis-py：pip install redis") from exc
        self._redis = redis.Redis.from_url(url)
        self._prefix = key_prefix
        self._lock = asyncio.Lock()

    async def save(self, thread_id: str, state: SynapseState) -> None:
        async with self._lock:
            await asyncio.to_thread(self._redis.set, self._prefix + thread_id, state.model_dump_json())

    async def load(self, thread_id: str) -> Optional[SynapseState]:
        raw = await asyncio.to_thread(self._redis.get, self._prefix + thread_id)
        return SynapseState.model_validate_json(raw) if raw else None

    async def delete(self, thread_id: str) -> None:
        async with self._lock:
            await asyncio.to_thread(self._redis.delete, self._prefix + thread_id)

    async def list_threads(self) -> List[str]:
        async with self._lock:
            keys = await asyncio.to_thread(self._redis.scan_iter, self._prefix + "*")
            return [k.decode().removeprefix(self._prefix) for k in keys]


# ============================================================================
# 可观测性：基于 on_node_start / on_node_end 钩子的 GraphTracer
# （色彩终端日志 + JSON Trace，二者可独立开关）
# ============================================================================


