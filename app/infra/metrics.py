"""app/metrics.py — Prometheus 指标收集。

提供请求量、延迟、错误率、token 消耗、成本等指标的收集和导出。
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

try:
    from prometheus_client import (
        Counter,
        Histogram,
        Gauge,
        CollectorRegistry,
        generate_latest,
        CONTENT_TYPE_LATEST,
    )
    PROMETHEUS_AVAILABLE = True
except ImportError:
    PROMETHEUS_AVAILABLE = False


# ============================================================================
# 指标定义
# ============================================================================

if PROMETHEUS_AVAILABLE:
    # 请求量
    REQUEST_COUNT = Counter(
        "synapse_agent_requests_total",
        "Total number of requests",
        ["endpoint", "method", "status"],
    )

    # 请求延迟
    REQUEST_LATENCY = Histogram(
        "synapse_agent_request_duration_seconds",
        "Request duration in seconds",
        ["endpoint", "method"],
        buckets=(0.01, 0.05, 0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0),
    )

    # 错误率
    ERROR_COUNT = Counter(
        "synapse_agent_errors_total",
        "Total number of errors",
        ["endpoint", "error_type"],
    )

    # LLM 调用
    LLM_CALL_COUNT = Counter(
        "synapse_agent_llm_calls_total",
        "Total number of LLM calls",
        ["model", "status"],
    )

    LLM_LATENCY = Histogram(
        "synapse_agent_llm_duration_seconds",
        "LLM call duration in seconds",
        ["model"],
        buckets=(0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0),
    )

    # Token 消耗
    TOKEN_USAGE = Counter(
        "synapse_agent_tokens_total",
        "Total token usage",
        ["model", "token_type"],  # token_type: prompt/completion/total
    )

    # 成本估算
    COST_ESTIMATE = Counter(
        "synapse_agent_cost_estimate_total",
        "Estimated cost in USD",
        ["model"],
    )

    # 工具调用
    TOOL_CALL_COUNT = Counter(
        "synapse_agent_tool_calls_total",
        "Total number of tool calls",
        ["tool_name", "status"],
    )

    TOOL_LATENCY = Histogram(
        "synapse_agent_tool_duration_seconds",
        "Tool call duration in seconds",
        ["tool_name"],
        buckets=(0.01, 0.05, 0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0),
    )

    # 活跃会话
    ACTIVE_SESSIONS = Gauge(
        "synapse_agent_active_sessions",
        "Number of active sessions",
    )

    # 队列深度
    QUEUE_DEPTH = Gauge(
        "synapse_agent_queue_depth",
        "Current queue depth",
        ["queue_name"],
    )

    # 会话累计创建数
    SESSIONS_TOTAL = Counter(
        "synapse_agent_sessions_total",
        "Total created sessions",
    )

    # 消息累计（按 role 区分）
    MESSAGES_TOTAL = Counter(
        "synapse_agent_messages_total",
        "Total number of messages",
        ["role"],
    )

    # Agent 错误累计（按错误类型区分）
    AGENT_ERRORS_TOTAL = Counter(
        "synapse_agent_agent_errors_total",
        "Total agent errors",
        ["type"],
    )


# ============================================================================
# 指标收集器
# ============================================================================

class MetricsCollector:
    """指标收集器。

    提供便捷的指标收集方法，支持 Prometheus 和内部统计两种模式。
    """

    def __init__(self, enable_prometheus: bool = True):
        """初始化指标收集器。

        Args:
            enable_prometheus: 是否启用 Prometheus 指标
        """
        self.enable_prometheus = enable_prometheus and PROMETHEUS_AVAILABLE
        self._internal_stats: Dict[str, Any] = {
            "requests": 0,
            "errors": 0,
            "llm_calls": 0,
            "tool_calls": 0,
            "total_tokens": 0,
            "total_cost": 0.0,
        }

    # ---------- 请求指标 ----------

    def record_request(self, endpoint: str, method: str, status: int, duration: float) -> None:
        """记录请求指标。

        Args:
            endpoint: 端点名称
            method: HTTP 方法
            status: HTTP 状态码
            duration: 请求耗时（秒）
        """
        self._internal_stats["requests"] += 1
        if status >= 400:
            self._internal_stats["errors"] += 1

        if self.enable_prometheus:
            REQUEST_COUNT.labels(
                endpoint=endpoint,
                method=method,
                status=str(status),
            ).inc()
            REQUEST_LATENCY.labels(
                endpoint=endpoint,
                method=method,
            ).observe(duration)

    def record_error(self, endpoint: str, error_type: str) -> None:
        """记录错误。

        Args:
            endpoint: 端点名称
            error_type: 错误类型
        """
        if self.enable_prometheus:
            ERROR_COUNT.labels(
                endpoint=endpoint,
                error_type=error_type,
            ).inc()

    # ---------- LLM 指标 ----------

    def record_llm_call(
        self,
        model: str,
        status: str,
        duration: float,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost: float = 0.0,
    ) -> None:
        """记录 LLM 调用指标。

        Args:
            model: 模型名称
            status: 调用状态（success/error）
            duration: 调用耗时（秒）
            prompt_tokens: 提示 token 数
            completion_tokens: 完成 token 数
            cost: 估算成本（USD）
        """
        self._internal_stats["llm_calls"] += 1
        total_tokens = prompt_tokens + completion_tokens
        self._internal_stats["total_tokens"] += total_tokens
        self._internal_stats["total_cost"] += cost

        if self.enable_prometheus:
            LLM_CALL_COUNT.labels(model=model, status=status).inc()
            LLM_LATENCY.labels(model=model).observe(duration)
            if prompt_tokens > 0:
                TOKEN_USAGE.labels(model=model, token_type="prompt").inc(prompt_tokens)
            if completion_tokens > 0:
                TOKEN_USAGE.labels(model=model, token_type="completion").inc(completion_tokens)
            if total_tokens > 0:
                TOKEN_USAGE.labels(model=model, token_type="total").inc(total_tokens)
            if cost > 0:
                COST_ESTIMATE.labels(model=model).inc(cost)

    # ---------- 工具指标 ----------

    def record_tool_call(self, tool_name: str, status: str, duration: float) -> None:
        """记录工具调用指标。

        Args:
            tool_name: 工具名称
            status: 调用状态（success/error）
            duration: 调用耗时（秒）
        """
        self._internal_stats["tool_calls"] += 1

        if self.enable_prometheus:
            TOOL_CALL_COUNT.labels(tool_name=tool_name, status=status).inc()
            TOOL_LATENCY.labels(tool_name=tool_name).observe(duration)

    # ---------- 会话指标 ----------

    def set_active_sessions(self, count: int) -> None:
        """设置活跃会话数。

        Args:
            count: 活跃会话数
        """
        if self.enable_prometheus:
            ACTIVE_SESSIONS.set(count)

    def set_queue_depth(self, queue_name: str, depth: int) -> None:
        """设置队列深度。

        Args:
            queue_name: 队列名称
            depth: 队列深度
        """
        if self.enable_prometheus:
            QUEUE_DEPTH.labels(queue_name=queue_name).set(depth)

    # ---------- 统计信息 ----------

    def get_internal_stats(self) -> Dict[str, Any]:
        """获取内部统计信息。

        Returns:
            内部统计字典
        """
        return dict(self._internal_stats)

    def generate_metrics(self) -> tuple[bytes, str]:
        """生成 Prometheus 指标数据。

        Returns:
            (指标数据 bytes, Content-Type)
        """
        if not self.enable_prometheus:
            return b"# Prometheus metrics not available\n", "text/plain"
        return generate_latest(), CONTENT_TYPE_LATEST


# ============================================================================
# 上下文管理器
# ============================================================================

@contextmanager
def measure_time():
    """测量代码块执行时间的上下文管理器。

    Usage:
        with measure_time() as t:
            # do something
        duration = t['duration']
    """
    start = time.time()
    result = {"duration": 0.0}
    try:
        yield result
    finally:
        result["duration"] = time.time() - start


# ============================================================================
# 全局指标收集器实例
# ============================================================================

_metrics_collector: Optional[MetricsCollector] = None


def get_metrics_collector(enable_prometheus: bool = True) -> MetricsCollector:
    """获取全局指标收集器实例。

    Args:
        enable_prometheus: 是否启用 Prometheus 指标

    Returns:
        指标收集器实例
    """
    global _metrics_collector
    if _metrics_collector is None:
        _metrics_collector = MetricsCollector(enable_prometheus=enable_prometheus)
    return _metrics_collector

# ============================================================================
# 无副作用埋点辅助函数（prometheus_client 未安装时静默 no-op）
# ============================================================================

def record_llm_call(model: str, status: str, duration: float,
                    usage: Optional[Dict[str, Any]] = None) -> None:
    """记录一次 LLM 调用（次数/延迟/token）。失败静默，不影响主流程。"""
    if not PROMETHEUS_AVAILABLE:
        return
    try:
        prompt = completion = 0
        if isinstance(usage, dict):
            prompt = int(usage.get("prompt_tokens") or 0)
            completion = int(usage.get("completion_tokens") or 0)
        m = model or "unknown"
        LLM_CALL_COUNT.labels(model=m, status=status).inc()
        LLM_LATENCY.labels(model=m).observe(duration)
        if prompt > 0:
            TOKEN_USAGE.labels(model=m, token_type="prompt").inc(prompt)
        if completion > 0:
            TOKEN_USAGE.labels(model=m, token_type="completion").inc(completion)
    except Exception:  # noqa: BLE001
        pass


def record_tool_call(tool_name: str, status: str, duration: float) -> None:
    """记录一次工具调用（次数/延迟）。失败静默。"""
    if not PROMETHEUS_AVAILABLE:
        return
    try:
        TOOL_CALL_COUNT.labels(tool_name=tool_name or "unknown", status=status).inc()
        TOOL_LATENCY.labels(tool_name=tool_name or "unknown").observe(duration)
    except Exception:  # noqa: BLE001
        pass


def record_http_request(endpoint: str, method: str, status: int,
                        duration: float) -> None:
    """记录一次 HTTP 请求（次数/延迟）。失败静默。"""
    if not PROMETHEUS_AVAILABLE:
        return
    try:
        REQUEST_COUNT.labels(endpoint=endpoint or "/", method=method,
                             status=str(status)).inc()
        REQUEST_LATENCY.labels(endpoint=endpoint or "/", method=method).observe(duration)
    except Exception:  # noqa: BLE001
        pass


def record_message(role: str) -> None:
    """记录一条消息（按 role）。失败静默。"""
    if not PROMETHEUS_AVAILABLE:
        return
    try:
        MESSAGES_TOTAL.labels(role=role or "unknown").inc()
    except Exception:  # noqa: BLE001
        pass


def record_session_created() -> None:
    """记录一次会话创建。失败静默。"""
    if not PROMETHEUS_AVAILABLE:
        return
    try:
        SESSIONS_TOTAL.inc()
    except Exception:  # noqa: BLE001
        pass


def record_agent_error(errtype: str) -> None:
    """记录一次 Agent 错误（按类型）。失败静默。"""
    if not PROMETHEUS_AVAILABLE:
        return
    try:
        AGENT_ERRORS_TOTAL.labels(type=errtype or "unknown").inc()
    except Exception:  # noqa: BLE001
        pass
