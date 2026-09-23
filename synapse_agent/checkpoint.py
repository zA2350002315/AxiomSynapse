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
        """返回已存储快照的**引用**（不深拷贝）。

        仅用于同进程内「复用刚由 save() 建好的深拷贝」以避免二次深拷贝：
        存储的快照对象从不被原地修改（save 只做整体 dict 替换），调用方不得
        原地 mutate 返回值——需要独立副本时走 load()。
        """
        return self._store.get(thread_id)

    async def delete(self, thread_id: str) -> None:
        self._store.pop(thread_id, None)

    async def list_threads(self) -> List[str]:
        return list(self._store)


class SQLiteCheckpointSaver(BaseCheckpointSaver):
    """SQLite 级实现（标准库 sqlite3）：state 以 JSON 序列化落盘。

    并发语义（2026-09-02 审计优化）：
    - WAL 模式：同一库单写 + 多读并发；
    - 写（save/delete）用**单写锁**串行（SQLite 单写者），read-modify 归属清晰；
    - 读（load/list_threads）用**短生命周期连接**且**不加全局锁**——SQLite 天然支持
      多连接并发读，去掉读锁无损正确性但显著释放高并发读吞吐（旧实现读写全被一把锁串行）。
    """

    def __init__(self, db_path: str = "synapse_checkpoints.db") -> None:
        self._db_path = db_path
        self._write_lock = asyncio.Lock()  # 仅保护写路径（单写者语义）
        self._is_memory = db_path == ":memory:"
        # 内存库：未命名共享内存库(cache=shared)是进程级全局共享，会跨实例泄漏；
        # 因此给每实例唯一命名，保证各 saver 相互隔离。共享内存库在「连接全关」时
        # 会销毁，须用长连接 `_anchor` 锚定到 saver 生命周期。
        self._uri = None
        if self._is_memory:
            self._uri = f"file:mem-{id(self):x}?mode=memory&cache=shared"
        self._anchor: Optional[sqlite3.Connection] = None
        # 建库（建表 + WAL 开关）一次性完成
        self._init_db()

    def _init_db(self) -> None:
        """建表（+ 文件库开 WAL），完成后文件连接即关。

        内存库特例：``:memory:`` 为每连接独立内存库，短生命周期连接不适用——
        建表连接关闭后其他连接看不到表；因此用命名共享内存 URI 使同一实例多连接
        共享同一内存库，并保留长连接 `_anchor` 防内存库被回收。
        """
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
        """会话连接上下文：**一律**用短生命周期连接（读-读并发，线程间互不干扰）。

        内存库特例：``:memory:`` 是每连接独立的，故用命名共享内存 URI
        （``cache=shared``）让同实例的多个连接看到同一份数据；``_anchor`` 仅用于
        **锚定**该内存库（连接全关即销毁），**不再作为工作连接复用**——单个连接被
        多线程共用不安全（共享游标与事务状态），此前内存模式正是把同一个
        ``_anchor`` 交给所有并发的 ``load()`` 与写路径，与本类「读-读并发」的设计
        承诺不符。
        """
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
        # updated_at 语义修正：此前误存 state.step_count（int），列名与内容不符
        updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

        def _do() -> None:
            # JSON 序列化是 CPU 密集操作，一并移入线程，避免阻塞事件循环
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
        # 文件库连接均为短生命周期，无需显式关闭；内存库释放锚定连接
        if self._anchor is not None:
            self._anchor.close()
            self._anchor = None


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


