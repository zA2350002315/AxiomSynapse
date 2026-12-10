"""app/graceful_shutdown.py — 优雅停机。

处理 SIGTERM/SIGINT 信号，实现优雅停机：
1. 停止接收新请求
2. 等待进行中的任务完成（带超时）
3. 保存状态
4. 关闭资源
5. 退出
"""
from __future__ import annotations

import asyncio
import logging
import signal
import time
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional

logger = logging.getLogger("synapse_agent.graceful_shutdown")


@dataclass
class ShutdownConfig:
    """优雅停机配置。"""
    timeout: float = 30.0  # 等待进行中任务的超时时间（秒）
    check_interval: float = 0.5  # 检查任务完成的间隔（秒）
    force_exit_on_timeout: bool = True  # 超时后是否强制退出


class GracefulShutdownManager:
    """优雅停机管理器。

    管理停机流程，支持注册停机回调函数。
    """

    def __init__(self, config: Optional[ShutdownConfig] = None):
        """初始化优雅停机管理器。

        Args:
            config: 停机配置
        """
        self.config = config or ShutdownConfig()
        self._shutdown_callbacks: List[Callable[[], None]] = []
        self._async_shutdown_callbacks: List[Callable[[], Any]] = []
        self._is_shutting_down = False
        self._shutdown_start_time: Optional[float] = None
        self._active_tasks: List[asyncio.Task] = []

    @property
    def is_shutting_down(self) -> bool:
        """是否正在停机。"""
        return self._is_shutting_down

    def register_shutdown_callback(self, callback: Callable[[], None]) -> None:
        """注册同步停机回调函数。

        Args:
            callback: 回调函数
        """
        self._shutdown_callbacks.append(callback)

    def register_async_shutdown_callback(self, callback: Callable[[], Any]) -> None:
        """注册异步停机回调函数。

        Args:
            callback: 异步回调函数
        """
        self._async_shutdown_callbacks.append(callback)

    def register_active_task(self, task: asyncio.Task) -> None:
        """注册进行中的任务。

        Args:
            task: asyncio 任务
        """
        self._active_tasks.append(task)

    def unregister_active_task(self, task: asyncio.Task) -> None:
        """注销进行中的任务。

        Args:
            task: asyncio 任务
        """
        if task in self._active_tasks:
            self._active_tasks.remove(task)

    async def wait_for_active_tasks(self) -> bool:
        """等待进行中的任务完成。

        Returns:
            True=所有任务完成，False=超时
        """
        if not self._active_tasks:
            return True

        logger.info(f"Waiting for {len(self._active_tasks)} active tasks to complete...")
        deadline = time.time() + self.config.timeout

        while self._active_tasks and time.time() < deadline:
            # 清理已完成的任务
            self._active_tasks = [t for t in self._active_tasks if not t.done()]
            if not self._active_tasks:
                break
            await asyncio.sleep(self.config.check_interval)

        if self._active_tasks:
            logger.warning(f"Timeout waiting for {len(self._active_tasks)} tasks, cancelling...")
            for task in self._active_tasks:
                task.cancel()
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
            return False

        logger.info("All active tasks completed.")
        return True

    async def execute_shutdown_callbacks(self) -> None:
        """执行停机回调函数。"""
        # 执行同步回调
        for callback in self._shutdown_callbacks:
            try:
                callback()
            except Exception as exc:
                logger.error(f"Shutdown callback failed: {exc}")

        # 执行异步回调
        if self._async_shutdown_callbacks:
            await asyncio.gather(
                *[cb() for cb in self._async_shutdown_callbacks],
                return_exceptions=True,
            )

    async def shutdown(self, signum: Optional[int] = None, frame: Any = None) -> None:
        """执行优雅停机。

        Args:
            signum: 信号编号
            frame: 当前栈帧
        """
        if self._is_shutting_down:
            logger.warning("Already shutting down, ignoring duplicate signal.")
            return

        self._is_shutting_down = True
        self._shutdown_start_time = time.time()

        signal_name = signal.Signals(signum).name if signum else "manual"
        logger.info(f"Starting graceful shutdown (signal: {signal_name})...")

        try:
            # 1. 等待进行中的任务完成
            await self.wait_for_active_tasks()

            # 2. 执行停机回调
            await self.execute_shutdown_callbacks()

            shutdown_duration = time.time() - self._shutdown_start_time
            logger.info(f"Graceful shutdown completed in {shutdown_duration:.2f}s.")

        except Exception as exc:
            logger.error(f"Error during graceful shutdown: {exc}")
        finally:
            # 强制退出
            if self.config.force_exit_on_timeout:
                logger.info("Exiting process.")
                import os
                os._exit(0)

    def setup_signal_handlers(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        """设置信号处理器。

        Args:
            loop: 事件循环（None=使用当前循环）
        """
        if loop is None:
            loop = asyncio.get_event_loop()

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, lambda s=sig: asyncio.create_task(self.shutdown(s)))
                logger.info(f"Registered signal handler for {signal.Signals(sig).name}")
            except (NotImplementedError, RuntimeError):
                # Windows 不支持 add_signal_handler，使用 signal.signal
                signal.signal(sig, lambda s, f: asyncio.create_task(self.shutdown(s)))


# ============================================================================
# 全局优雅停机管理器实例
# ============================================================================

_shutdown_manager: Optional[GracefulShutdownManager] = None


def get_shutdown_manager(config: Optional[ShutdownConfig] = None) -> GracefulShutdownManager:
    """获取全局优雅停机管理器实例。

    Args:
        config: 停机配置

    Returns:
        优雅停机管理器实例
    """
    global _shutdown_manager
    if _shutdown_manager is None:
        _shutdown_manager = GracefulShutdownManager(config=config)
    return _shutdown_manager
