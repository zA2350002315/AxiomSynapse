"""app/health.py — 健康检查端点。

提供 /healthz（存活检查）和 /readyz（就绪检查）端点。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class HealthStatus:
    """健康状态。"""
    status: str  # "healthy" / "unhealthy" / "degraded"
    checks: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    version: str = "1.0.0"
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "checks": self.checks,
            "version": self.version,
            "timestamp": self.timestamp,
        }


class HealthChecker:
    """健康检查器。

    管理多个健康检查项，支持存活检查和就绪检查。
    """

    def __init__(self, version: str = "1.0.0"):
        """初始化健康检查器。

        Args:
            version: 应用版本号
        """
        self.version = version
        self._liveness_checks: Dict[str, Callable[[], bool]] = {}
        self._readiness_checks: Dict[str, Callable[[], bool]] = {}
        self._start_time = time.time()

    def add_liveness_check(self, name: str, check_fn: Callable[[], bool]) -> None:
        """添加存活检查项。

        Args:
            name: 检查项名称
            check_fn: 检查函数（返回 True=健康，False=不健康）
        """
        self._liveness_checks[name] = check_fn

    def add_readiness_check(self, name: str, check_fn: Callable[[], bool]) -> None:
        """添加就绪检查项。

        Args:
            name: 检查项名称
            check_fn: 检查函数（返回 True=就绪，False=未就绪）
        """
        self._readiness_checks[name] = check_fn

    def check_liveness(self) -> HealthStatus:
        """执行存活检查。

        Returns:
            健康状态
        """
        checks = {}
        all_healthy = True

        for name, check_fn in self._liveness_checks.items():
            try:
                healthy = check_fn()
                checks[name] = {"status": "healthy" if healthy else "unhealthy"}
                if not healthy:
                    all_healthy = False
            except Exception as exc:
                checks[name] = {"status": "error", "error": str(exc)}
                all_healthy = False

        status = "healthy" if all_healthy else "unhealthy"
        return HealthStatus(
            status=status,
            checks=checks,
            version=self.version,
        )

    def check_readiness(self) -> HealthStatus:
        """执行就绪检查。

        Returns:
            健康状态
        """
        checks = {}
        all_ready = True

        for name, check_fn in self._readiness_checks.items():
            try:
                ready = check_fn()
                checks[name] = {"status": "ready" if ready else "not_ready"}
                if not ready:
                    all_ready = False
            except Exception as exc:
                checks[name] = {"status": "error", "error": str(exc)}
                all_ready = False

        # 添加上线时间信息
        checks["uptime"] = {
            "status": "ready",
            "uptime_seconds": time.time() - self._start_time,
        }

        status = "healthy" if all_ready else "degraded"
        return HealthStatus(
            status=status,
            checks=checks,
            version=self.version,
        )


# ============================================================================
# 全局健康检查器实例
# ============================================================================

_health_checker: Optional[HealthChecker] = None


def get_health_checker(version: str = "1.0.0") -> HealthChecker:
    """获取全局健康检查器实例。

    Args:
        version: 应用版本号

    Returns:
        健康检查器实例
    """
    global _health_checker
    if _health_checker is None:
        _health_checker = HealthChecker(version=version)
    return _health_checker


def setup_default_health_checks(
    checker: HealthChecker,
    *,
    redis_client: Any = None,
    vector_store: Any = None,
    llm_client: Any = None,
) -> None:
    """设置默认健康检查项。

    Args:
        checker: 健康检查器
        redis_client: Redis 客户端（可选）
        vector_store: 向量存储（可选）
        llm_client: LLM 客户端（可选）
    """
    # 存活检查：进程是否正常运行
    checker.add_liveness_check("process", lambda: True)

    # 就绪检查：依赖服务是否可用
    if redis_client is not None:
        def _check_redis() -> bool:
            try:
                return redis_client.ping()
            except Exception:
                return False
        checker.add_readiness_check("redis", _check_redis)

    if vector_store is not None:
        def _check_vector_store() -> bool:
            try:
                vector_store.count()
                return True
            except Exception:
                return False
        checker.add_readiness_check("vector_store", _check_vector_store)

    if llm_client is not None:
        def _check_llm() -> bool:
            try:
                # 简单的 LLM 健康检查（不实际调用）
                return hasattr(llm_client, "chat")
            except Exception:
                return False
        checker.add_readiness_check("llm", _check_llm)
