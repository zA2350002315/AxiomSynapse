"""AxiomSynapse · 持久化适配器：Memory / SQLite / Redis CheckpointSaver。
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from abc import ABC, abstractmethod
from contextlib import contextmanager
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

    def peek(self, thread_id: str) -> Optional[SynapseState]:
        """返回已存储快照的**引用**（不深拷贝）。"""
        return self._store.get(thread_id)

    async def delete(self, thread_id: str) -> None:
        self._store.pop(thread_id, None)

    async def list_threads(self) -> List[str]:
        return list(self._store)

class SQLiteCheckpointSaver(BaseCheckpointSaver):
    """SQLite 级实现（标准库 sqlite3）：state 以 JSON 序列化落盘。"""

    def __init__(self, db_path: str = "synapse_checkpoints.db") -> None:
        self._db_path = db_path
        self._write_lock = asyncio.Lock()  # 仅保护写路径（单写者语义）
        self._is_memory = db_path == ":memory:"
        self._uri = None
        if self._is_memory:
            self._uri = f"file:mem-{id(self):x}?mode=memory&cache=shared"
        self._anchor: Optional[sqlite3.Connection] = None
        self._init_db()

    def _init_db(self) -> None:
        """建表（+ 文件库开 WAL），完成后文件连接即关。"""
        if self._is_memory:
            anchor = sqlite3.connect(self._uri, uri=True, check_same_thread=False)
            anchor.execute(
                "CREATE TABLE IF NOT EXISTS checkpoints ("
                "thread_id TEXT PRIMARY KEY, state_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            anchor.commit()
            self._anchor = anchor
            return
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS checkpoints ("
                "thread_id TEXT PRIMARY KEY, state_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def _conn(self):
        """会话连接上下文：**一律**用短生命周期连接（读-读并发，线程间互不干扰）。"""
        if self._is_memory:
            conn = sqlite3.connect(self._uri, uri=True, check_same_thread=False)
            try:
                yield conn
            finally:
                conn.close()
            return
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
        finally:
            conn.close()

    async def save(self, thread_id: str, state: SynapseState) -> None:
        updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

        def _do() -> None:
            payload = state.model_dump_json()
            with self._conn() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO checkpoints (thread_id, state_json, updated_at)"
                    " VALUES (?, ?, ?)",
                    (thread_id, payload, updated_at),
                )
                conn.commit()

        async with self._write_lock:
            await asyncio.to_thread(_do)

    async def load(self, thread_id: str) -> Optional[SynapseState]:
        def _do() -> Optional[str]:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT state_json FROM checkpoints WHERE thread_id = ?", (thread_id,)
                ).fetchone()
                return row[0] if row is not None else None

        payload = await asyncio.to_thread(_do)  # 读不抢写锁：读-读并发、读-写经 WAL 并发
        return SynapseState.model_validate_json(payload) if payload else None

    async def delete(self, thread_id: str) -> None:
        def _do() -> None:
            with self._conn() as conn:
                conn.execute("DELETE FROM checkpoints WHERE thread_id = ?", (thread_id,))
                conn.commit()

        async with self._write_lock:
            await asyncio.to_thread(_do)

    async def list_threads(self) -> List[str]:
        def _do() -> List[str]:
            with self._conn() as conn:
                row = conn.execute("SELECT thread_id FROM checkpoints")
                return [r[0] for r in row.fetchall()]

        return await asyncio.to_thread(_do)

    def close(self) -> None:
        if self._anchor is not None:
            self._anchor.close()
            self._anchor = None

class RedisCheckpointSaver(BaseCheckpointSaver):
    """Redis 级 Checkpoint（redis-py 惰性导入；未安装时构造即报错，零依赖原则下按需启用）。"""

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

