"""app/performance — 性能优化模块。

提供批量推理、连接池、LRU 缓存、并发请求合并等性能优化工具。
"""
from app.performance.batching import BatchProcessor, BatchItem, BatchResult
from app.performance.connection_pool import ConnectionPool, PooledConnection
from app.performance.lru_cache import LRUCache, AsyncLRUCache
from app.performance.request_merger import RequestMerger, MergedRequest

__all__ = [
    # 批量推理
    "BatchProcessor",
    "BatchItem",
    "BatchResult",
    # 连接池
    "ConnectionPool",
    "PooledConnection",
    # LRU 缓存
    "LRUCache",
    "AsyncLRUCache",
    # 请求合并
    "RequestMerger",
    "MergedRequest",
]
