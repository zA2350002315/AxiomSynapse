"""app/performance/connection_pool.py — 连接池管理。

提供 HTTP / 数据库 / Redis 连接池管理。
"""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class PooledConnection:
    """池化连接。"""
    conn: Any
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)
    use_count: int = 0

    def touch(self):
        """更新使用时间和计数。"""
        self.last_used_at = time.time()
        self.use_count += 1


class ConnectionPool:
    """通用连接池。

    支持异步连接创建、空闲连接回收、最大连接数限制。
    """

    def __init__(
        self,
        create_func: Callable[[], Any],
        close_func: Optional[Callable[[Any], None]] = None,
        max_size: int = 10,
        min_size: int = 1,
        max_idle_time: float = 300.0,  # 5 分钟
        max_lifetime: float = 1800.0,  # 30 分钟
        acquire_timeout: float = 30.0,
    ):
        """初始化连接池。

        Args:
            create_func: 创建连接的函数
            close_func: 关闭连接的函数
            max_size: 最大连接数
            min_size: 最小连接数
            max_idle_time: 最大空闲时间（秒）
            max_lifetime: 连接最大生命周期（秒）
            acquire_timeout: 获取连接超时（秒）
        """
        self.create_func = create_func
        self.close_func = close_func or (lambda conn: None)
        self.max_size = max_size
        self.min_size = min_size
        self.max_idle_time = max_idle_time
        self.max_lifetime = max_lifetime
        self.acquire_timeout = acquire_timeout

        self._pool: asyncio.Queue[PooledConnection] = asyncio.Queue(maxsize=max_size)
        self._total_connections = 0
        self._lock = asyncio.Lock()
        self._closed = False

        self._stats = {
            "total_created": 0,
            "total_closed": 0,
            "total_acquired": 0,
            "total_released": 0,
            "pool_hits": 0,
            "pool_misses": 0,
        }

    async def initialize(self):
        """初始化连接池，创建最小连接数。"""
        for _ in range(self.min_size):
            conn = await self._create_connection()
            await self._pool.put(conn)

    async def _create_connection(self) -> PooledConnection:
        """创建新连接。"""
        if asyncio.iscoroutinefunction(self.create_func):
            raw_conn = await self.create_func()
        else:
            raw_conn = self.create_func()

        pooled = PooledConnection(conn=raw_conn)
        self._total_connections += 1
        self._stats["total_created"] += 1
        return pooled

    async def acquire(self) -> PooledConnection:
        """获取连接。

        Returns:
            池化连接

        Raises:
            asyncio.TimeoutError: 获取超时
            RuntimeError: 连接池已关闭
        """
        if self._closed:
            raise RuntimeError("连接池已关闭")

        self._stats["total_acquired"] += 1

        # 尝试从池中获取
        try:
            conn = await asyncio.wait_for(self._pool.get(), timeout=self.acquire_timeout)
            self._stats["pool_hits"] += 1

            # 检查连接是否过期
            now = time.time()
            if (now - conn.last_used_at > self.max_idle_time or
                    now - conn.created_at > self.max_lifetime):
                # 关闭过期连接，创建新连接
                await self._close_connection(conn)
                conn = await self._create_connection()

            return conn
        except asyncio.QueueEmpty:
            pass
        except asyncio.TimeoutError:
            # 池中没有可用连接，尝试创建新连接
            pass

        # 池为空，创建新连接（如果未达到上限）
        async with self._lock:
            if self._total_connections < self.max_size:
                self._stats["pool_misses"] += 1
                return await self._create_connection()

        # 达到上限，等待
        conn = await asyncio.wait_for(self._pool.get(), timeout=self.acquire_timeout)
        return conn

    async def release(self, conn: PooledConnection):
        """释放连接回池。

        Args:
            conn: 池化连接
        """
        if self._closed:
            await self._close_connection(conn)
            return

        conn.touch()
        self._stats["total_released"] += 1

        try:
            self._pool.put_nowait(conn)
        except asyncio.QueueFull:
            # 池已满，关闭连接
            await self._close_connection(conn)

    async def _close_connection(self, conn: PooledConnection):
        """关闭连接。"""
        try:
            if asyncio.iscoroutinefunction(self.close_func):
                await self.close_func(conn.conn)
            else:
                self.close_func(conn.conn)
        except Exception as e:
                import logging
                logging.getLogger(__name__).warning("操作失败: %s", e)
        finally:
            self._total_connections -= 1
            self._stats["total_closed"] += 1

    @asynccontextmanager
    async def connection(self):
        """上下文管理器形式的连接获取。

        Usage:
            async with pool.connection() as conn:
                # use conn.conn
                ...
        """
        conn = await self.acquire()
        try:
            yield conn
        finally:
            await self.release(conn)

    async def close(self):
        """关闭连接池，释放所有连接。"""
        self._closed = True

        while not self._pool.empty():
            try:
                conn = self._pool.get_nowait()
                await self._close_connection(conn)
            except asyncio.QueueEmpty:
                break

    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息。"""
        return {
            **self._stats,
            "current_connections": self._total_connections,
            "idle_connections": self._pool.qsize(),
            "in_use_connections": self._total_connections - self._pool.qsize(),
        }
