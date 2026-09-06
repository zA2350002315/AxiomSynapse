"""app/performance/batching.py — 批量推理。

将多个请求合并为批量调用 LLM，降低 token 成本和延迟。
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass
class BatchItem:
    """批量请求项。"""
    request_id: str
    messages: List[Dict[str, Any]]
    future: asyncio.Future
    created_at: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class BatchResult:
    """批量结果。"""
    request_id: str
    response: Optional[str] = None
    error: Optional[str] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    duration: float = 0.0


class BatchProcessor:
    """批量处理器。

    将多个请求合并为批量调用，支持动态批量大小和超时刷新。
    """

    def __init__(
        self,
        process_func: Callable[[List[BatchItem]], List[BatchResult]],
        max_batch_size: int = 32,
        max_wait_time: float = 0.1,  # 100ms
        max_queue_size: int = 1024,
    ):
        """初始化批量处理器。

        Args:
            process_func: 批量处理函数
            max_batch_size: 最大批量大小
            max_wait_time: 最大等待时间（秒）
            max_queue_size: 最大队列大小
        """
        self.process_func = process_func
        self.max_batch_size = max_batch_size
        self.max_wait_time = max_wait_time
        self.max_queue_size = max_queue_size

        self._queue: asyncio.Queue[BatchItem] = asyncio.Queue(maxsize=max_queue_size)
        self._processor_task: Optional[asyncio.Task] = None
        self._running = False
        self._stats = {
            "total_requests": 0,
            "total_batches": 0,
            "avg_batch_size": 0.0,
            "avg_wait_time": 0.0,
        }

    async def start(self):
        """启动批量处理器。"""
        if self._running:
            return
        self._running = True
        self._processor_task = asyncio.create_task(self._process_loop())

    async def stop(self):
        """停止批量处理器。"""
        self._running = False
        if self._processor_task:
            self._processor_task.cancel()
            try:
                await self._processor_task
            except asyncio.CancelledError:
                pass
            self._processor_task = None

    async def submit(self, messages: List[Dict[str, Any]], metadata: Optional[Dict[str, Any]] = None) -> BatchResult:
        """提交请求到批量队列。

        Args:
            messages: 请求消息
            metadata: 元数据

        Returns:
            批量结果
        """
        if not self._running:
            await self.start()

        request_id = f"req_{int(time.time() * 1000)}_{id(messages)}"
        loop = asyncio.get_event_loop()
        future = loop.create_future()

        item = BatchItem(
            request_id=request_id,
            messages=messages,
            future=future,
            metadata=metadata or {},
        )

        try:
            await self._queue.put(item)
        except asyncio.QueueFull:
            return BatchResult(
                request_id=request_id,
                error="队列已满",
            )

        self._stats["total_requests"] += 1

        try:
            result = await future
            return result
        except Exception as exc:
            return BatchResult(
                request_id=request_id,
                error=str(exc),
            )

    async def _process_loop(self):
        """批量处理循环。"""
        while self._running:
            try:
                batch = await self._collect_batch()
                if batch:
                    await self._process_batch(batch)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                # 记录错误但继续运行
                print(f"批量处理错误: {exc}")

    async def _collect_batch(self) -> List[BatchItem]:
        """收集一批请求。"""
        batch: List[BatchItem] = []

        try:
            # 等待第一个请求
            first_item = await asyncio.wait_for(
                self._queue.get(),
                timeout=self.max_wait_time,
            )
            batch.append(first_item)

            # 收集更多请求，直到达到批量大小或超时
            deadline = time.time() + self.max_wait_time
            while len(batch) < self.max_batch_size and time.time() < deadline:
                try:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        break
                    item = await asyncio.wait_for(
                        self._queue.get(),
                        timeout=min(remaining, 0.01),
                    )
                    batch.append(item)
                except asyncio.TimeoutError:
                    break

        except asyncio.TimeoutError:
            pass

        return batch

    async def _process_batch(self, batch: List[BatchItem]):
        """处理一批请求。"""
        start_time = time.time()
        self._stats["total_batches"] += 1

        try:
            # 调用批量处理函数
            if asyncio.iscoroutinefunction(self.process_func):
                results = await self.process_func(batch)
            else:
                results = self.process_func(batch)

            # 将结果分配给对应的 future
            result_map = {r.request_id: r for r in results}
            for item in batch:
                result = result_map.get(item.request_id)
                if result is None:
                    result = BatchResult(
                        request_id=item.request_id,
                        error="未收到结果",
                    )
                result.duration = time.time() - start_time
                if not item.future.done():
                    item.future.set_result(result)

        except Exception as exc:
            # 出错时所有请求都返回错误
            for item in batch:
                if not item.future.done():
                    item.future.set_result(BatchResult(
                        request_id=item.request_id,
                        error=str(exc),
                        duration=time.time() - start_time,
                    ))

        # 更新统计
        wait_times = [time.time() - item.created_at for item in batch]
        self._stats["avg_batch_size"] = (
            self._stats["avg_batch_size"] * 0.9 + len(batch) * 0.1
        )
        self._stats["avg_wait_time"] = (
            self._stats["avg_wait_time"] * 0.9 + (sum(wait_times) / len(wait_times)) * 0.1
        )

    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息。"""
        return dict(self._stats)
