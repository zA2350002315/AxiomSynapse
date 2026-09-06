"""app/performance/lru_cache.py — LRU 缓存。

提供带 TTL 和容量限制的 LRU 缓存，用于大对象按需加载和淘汰。
"""
from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any, Callable, Dict, Optional, Tuple


class LRUCache:
    """LRU 缓存。

    支持容量限制、TTL 过期、统计信息。
    """

    def __init__(
        self,
        max_size: int = 1000,
        ttl: Optional[float] = None,
        name: str = "default",
    ):
        """初始化 LRU 缓存。

        Args:
            max_size: 最大缓存条目数
            ttl: 条目过期时间（秒），None 表示不过期
            name: 缓存名称
        """
        self.max_size = max_size
        self.ttl = ttl
        self.name = name

        self._cache: OrderedDict[str, Tuple[Any, float]] = OrderedDict()
        self._stats = {
            "hits": 0,
            "misses": 0,
            "evictions": 0,
            "expirations": 0,
        }

    def get(self, key: str) -> Optional[Any]:
        """获取缓存值。

        Args:
            key: 缓存键

        Returns:
            缓存值，不存在或已过期返回 None
        """
        if key not in self._cache:
            self._stats["misses"] += 1
            return None

        value, expire_at = self._cache[key]

        # 检查是否过期
        if self.ttl and expire_at < time.time():
            del self._cache[key]
            self._stats["expirations"] += 1
            self._stats["misses"] += 1
            return None

        # 移动到末尾（最近使用）
        self._cache.move_to_end(key)
        self._stats["hits"] += 1
        return value

    def set(self, key: str, value: Any, ttl: Optional[float] = None) -> None:
        """设置缓存值。

        Args:
            key: 缓存键
            value: 缓存值
            ttl: 本条目的过期时间（秒），覆盖默认 ttl
        """
        expire_at = time.time() + (ttl if ttl is not None else self.ttl if self.ttl else float("inf"))

        if key in self._cache:
            self._cache.move_to_end(key)
        self._cache[key] = (value, expire_at)

        # 超出容量时淘汰最旧的条目
        while len(self._cache) > self.max_size:
            self._cache.popitem(last=False)
            self._stats["evictions"] += 1

    def delete(self, key: str) -> bool:
        """删除缓存条目。

        Args:
            key: 缓存键

        Returns:
            是否删除成功
        """
        if key in self._cache:
            del self._cache[key]
            return True
        return False

    def clear(self) -> None:
        """清空缓存。"""
        self._cache.clear()

    def has(self, key: str) -> bool:
        """检查键是否存在（未过期）。"""
        return self.get(key) is not None

    def keys(self) -> list:
        """获取所有键（未过期）。"""
        now = time.time()
        return [
            k for k, (_, expire_at) in self._cache.items()
            if expire_at >= now
        ]

    def size(self) -> int:
        """获取当前缓存大小（包含过期条目）。"""
        return len(self._cache)

    def cleanup_expired(self) -> int:
        """清理过期条目。

        Returns:
            清理的条目数
        """
        now = time.time()
        expired_keys = [
            k for k, (_, expire_at) in self._cache.items()
            if expire_at < now
        ]
        for key in expired_keys:
            del self._cache[key]
        self._stats["expirations"] += len(expired_keys)
        return len(expired_keys)

    def get_or_set(self, key: str, func: Callable[[], Any], ttl: Optional[float] = None) -> Any:
        """获取缓存值，不存在时调用函数生成并缓存。

        Args:
            key: 缓存键
            func: 生成值的函数
            ttl: 过期时间

        Returns:
            缓存值
        """
        value = self.get(key)
        if value is None:
            value = func()
            self.set(key, value, ttl)
        return value

    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息。"""
        total = self._stats["hits"] + self._stats["misses"]
        hit_rate = self._stats["hits"] / total if total > 0 else 0.0
        return {
            "name": self.name,
            "size": len(self._cache),
            "max_size": self.max_size,
            "ttl": self.ttl,
            "hits": self._stats["hits"],
            "misses": self._stats["misses"],
            "evictions": self._stats["evictions"],
            "expirations": self._stats["expirations"],
            "hit_rate": hit_rate,
        }


class AsyncLRUCache(LRUCache):
    """异步版本的 LRU 缓存。"""

    async def get_or_set_async(self, key: str, func: Callable[[], Any], ttl: Optional[float] = None) -> Any:
        """异步获取缓存值，不存在时调用异步函数生成并缓存。"""
        value = self.get(key)
        if value is None:
            value = await func()
            self.set(key, value, ttl)
        return value
