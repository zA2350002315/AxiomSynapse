"""app/performance/request_merger.py — 并发请求合并。

将相同查询的并发请求合并，避免重复计算。
"""
from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class MergedRequest:
    """合并的请求。"""
    key: str
    future: asyncio.Future
    created_at: float = field(default_factory=time.time)


class RequestMerger:
    """并发请求合并器。

    相同 key 的并发请求会被合并，只执行一次计算，结果共享给所有等待者。
    """

    def __init__(
        self,
        process_func: Callable[[str], Any],
        max_wait_time: float = 5.0,
        max_merged_requests: int = 100,
    ):
        """初始化请求合并器。

        Args:
            process_func: 处理函数（接收 key，返回结果）
            max_wait_time: 最大等待时间（秒）
            max_merged_requests: 最大合并请求数
        """
        self.process_func = process_func
        self.max_wait_time = max_wait_time
        self.max_merged_requests = max_merged_requests

        self._pending: Dict[str, List[MergedRequest]] = {}
        self._lock = asyncio.Lock()
        self._stats = {
            "total_requests": 0,
            "merged_requests": 0,
            "total_computations": 0,
            "avg_savings": 0.0,
        }

    @staticmethod
    def make_key(*args, **kwargs) -> str:
        """生成请求 key。"""
        key_str = str(args) + str(sorted(kwargs.items()))
        return hashlib.md5(key_str.encode()).hexdigest()

    async def submit(self, key: str, *args, **kwargs) -> Any:
        """提交请求。

        Args:
            key: 请求 key（相同 key 会被合并）
            *args, **kwargs: 传递给处理函数的参数

        Returns:
            处理结果
        """
        self._stats["total_requests"] += 1
        loop = asyncio.get_event_loop()
        future = loop.create_future()

        async with self._lock:
            if key in self._pending:
                # 已有相同请求在处理，加入等待列表
                if len(self._pending[key]) < self.max_merged_requests:
                    self._pending[key].append(MergedRequest(key=key, future=future))
                    self._stats["merged_requests"] += 1
                else:
                    # 达到上限，独立执行
                    future.set_result(await self._execute(key, *args, **kwargs))
                    return future.result()
            else:
                # 第一个请求，开始处理
                self._pending[key] = [MergedRequest(key=key, future=future)]
                asyncio.create_task(self._process(key, *args, **kwargs))

        try:
            return await asyncio.wait_for(future, timeout=self.max_wait_time)
        except asyncio.TimeoutError:
            if not future.done():
                future.set_exception(TimeoutError(f"请求超时: {key}"))
            raise

    async def _process(self, key: str, *args, **kwargs):
        """处理请求并通知所有等待者。"""
        try:
            self._stats["total_computations"] += 1
            result = await self._execute(key, *args, **kwargs)

            async with self._lock:
                requests = self._pending.pop(key, [])
                for req in requests:
                    if not req.future.done():
                        req.future.set_result(result)

            # 更新统计
            if len(requests) > 1:
                savings = (len(requests) - 1) / len(requests)
                self._stats["avg_savings"] = (
                    self._stats["avg_savings"] * 0.9 + savings * 0.1
                )

        except Exception as exc:
            async with self._lock:
                requests = self._pending.pop(key, [])
                for req in requests:
                    if not req.future.done():
                        req.future.set_exception(exc)

    async def _execute(self, key: str, *args, **kwargs) -> Any:
        """执行处理函数。"""
        if asyncio.iscoroutinefunction(self.process_func):
            return await self.process_func(key, *args, **kwargs)
        else:
            return self.process_func(key, *args, **kwargs)

    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息。"""
        return {
            **self._stats,
            "pending_keys": len(self._pending),
            "pending_requests": sum(len(v) for v in self._pending.values()),
        }
