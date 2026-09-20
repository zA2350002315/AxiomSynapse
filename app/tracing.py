"""app/tracing.py — 分布式追踪。

提供 OpenTelemetry 集成，trace_id 贯穿 HTTP→图引擎→LLM→工具。
"""
from __future__ import annotations

import contextvars
import logging
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

logger = logging.getLogger("synapse_agent.tracing")

# 全局 trace_id 上下文变量
_trace_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("trace_id", default=None)
_span_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("span_id", default=None)


# ============================================================================
# 追踪上下文
# ============================================================================

@dataclass
class TraceContext:
    """追踪上下文。"""
    trace_id: str
    span_id: str
    parent_span_id: Optional[str] = None
    service_name: str = "axiom-synapse"
    attributes: Dict[str, Any] = field(default_factory=dict)
    start_time: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "service_name": self.service_name,
            "attributes": self.attributes,
            "start_time": self.start_time,
        }


@dataclass
class Span:
    """追踪跨度。"""
    name: str
    context: TraceContext
    end_time: Optional[float] = None
    status: str = "ok"  # ok/error
    error_message: Optional[str] = None

    @property
    def duration(self) -> float:
        """持续时间（秒）。"""
        if self.end_time:
            return self.end_time - self.context.start_time
        return time.time() - self.context.start_time

    def set_attribute(self, key: str, value: Any) -> None:
        """设置属性。"""
        self.context.attributes[key] = value

    def set_status(self, status: str, error_message: Optional[str] = None) -> None:
        """设置状态。"""
        self.status = status
        self.error_message = error_message

    def end(self) -> None:
        """结束跨度。"""
        self.end_time = time.time()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "trace_id": self.context.trace_id,
            "span_id": self.context.span_id,
            "parent_span_id": self.context.parent_span_id,
            "service_name": self.context.service_name,
            "attributes": self.context.attributes,
            "start_time": self.context.start_time,
            "end_time": self.end_time,
            "duration": self.duration,
            "status": self.status,
            "error_message": self.error_message,
        }


# ============================================================================
# 追踪器
# ============================================================================

class Tracer:
    """追踪器。

    提供分布式追踪功能，支持 OpenTelemetry 导出。
    """

    def __init__(
        self,
        service_name: str = "axiom-synapse",
        otlp_endpoint: Optional[str] = None,
        enabled: bool = True,
    ):
        """初始化追踪器。

        Args:
            service_name: 服务名称
            otlp_endpoint: OpenTelemetry OTLP 端点（None=不导出）
            enabled: 是否启用追踪
        """
        self.service_name = service_name
        self.otlp_endpoint = otlp_endpoint
        self.enabled = enabled
        self._spans: Dict[str, Span] = {}
        self._otel_tracer = None

        if enabled and otlp_endpoint:
            self._init_otel()

    def _init_otel(self) -> None:
        """初始化 OpenTelemetry。"""
        try:
            from opentelemetry import trace
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

            provider = TracerProvider()
            exporter = OTLPSpanExporter(endpoint=self.otlp_endpoint, insecure=True)
            processor = BatchSpanProcessor(exporter)
            provider.add_span_processor(processor)
            trace.set_tracer_provider(provider)
            self._otel_tracer = trace.get_tracer(self.service_name)
            logger.info(f"OpenTelemetry 追踪已初始化，端点: {self.otlp_endpoint}")
        except ImportError:
            logger.warning("OpenTelemetry 库未安装，将使用内部追踪。pip install opentelemetry-api opentelemetry-sdk opentelemetry-exporter-otlp")
        except Exception as exc:
            logger.warning(f"OpenTelemetry 初始化失败: {exc}")

    def start_span(
        self,
        name: str,
        attributes: Optional[Dict[str, Any]] = None,
        parent_span_id: Optional[str] = None,
    ) -> Span:
        """开始一个追踪跨度。

        Args:
            name: 跨度名称
            attributes: 属性
            parent_span_id: 父跨度 ID

        Returns:
            Span 对象
        """
        if not self.enabled:
            # 返回一个空的 span（不记录）
            ctx = TraceContext(
                trace_id="disabled",
                span_id="disabled",
                service_name=self.service_name,
            )
            return Span(name=name, context=ctx)

        # 获取或创建 trace_id
        trace_id = _trace_id_var.get() or str(uuid.uuid4())
        span_id = str(uuid.uuid4())[:16]

        # 如果没有指定 parent，使用当前 span 作为 parent
        if parent_span_id is None:
            parent_span_id = _span_id_var.get()

        ctx = TraceContext(
            trace_id=trace_id,
            span_id=span_id,
            parent_span_id=parent_span_id,
            service_name=self.service_name,
            attributes=attributes or {},
        )

        span = Span(name=name, context=ctx)
        self._spans[span_id] = span

        # 设置上下文变量
        _trace_id_var.set(trace_id)
        _span_id_var.set(span_id)

        # 如果启用了 OpenTelemetry，也创建 OTel span
        if self._otel_tracer:
            try:
                otel_span = self._otel_tracer.start_span(name)
                span._otel_span = otel_span
            except Exception as e:
                    logger.warning("操作失败: %s", e)

        return span

    def end_span(self, span: Span, status: str = "ok", error_message: Optional[str] = None) -> None:
        """结束追踪跨度。

        Args:
            span: 跨度对象
            status: 状态（ok/error）
            error_message: 错误信息
        """
        if not self.enabled or span.context.trace_id == "disabled":
            return

        span.set_status(status, error_message)
        span.end()

        # 结束 OpenTelemetry span
        if hasattr(span, '_otel_span') and span._otel_span:
            try:
                if status == "error":
                    span._otel_span.set_status(2)  # StatusCode.ERROR
                    if error_message:
                        span._otel_span.record_exception(Exception(error_message))
                span._otel_span.end()
            except Exception as e:
                    logger.warning("操作失败: %s", e)

        # 恢复父 span 上下文
        if span.context.parent_span_id:
            _span_id_var.set(span.context.parent_span_id)
        else:
            _span_id_var.set(None)

    @contextmanager
    def span(self, name: str, attributes: Optional[Dict[str, Any]] = None):
        """上下文管理器形式的跨度。

        Usage:
            with tracer.span("operation") as span:
                # do something
                span.set_attribute("key", "value")
        """
        span = self.start_span(name, attributes)
        try:
            yield span
            self.end_span(span, status="ok")
        except Exception as exc:
            self.end_span(span, status="error", error_message=str(exc))
            raise

    def get_current_trace_id(self) -> Optional[str]:
        """获取当前 trace_id。"""
        return _trace_id_var.get()

    def get_current_span_id(self) -> Optional[str]:
        """获取当前 span_id。"""
        return _span_id_var.get()

    def get_spans(self, trace_id: Optional[str] = None) -> List[Span]:
        """获取记录的跨度。

        Args:
            trace_id: 按 trace_id 过滤

        Returns:
            跨度列表
        """
        if trace_id:
            return [s for s in self._spans.values() if s.context.trace_id == trace_id]
        return list(self._spans.values())

    def clear_spans(self) -> None:
        """清除记录的跨度。"""
        self._spans.clear()


# ============================================================================
# 全局追踪器实例
# ============================================================================

_tracer: Optional[Tracer] = None


def get_tracer(
    service_name: str = "axiom-synapse",
    otlp_endpoint: Optional[str] = None,
    enabled: bool = True,
) -> Tracer:
    """获取全局追踪器实例。

    Args:
        service_name: 服务名称
        otlp_endpoint: OpenTelemetry OTLP 端点
        enabled: 是否启用追踪

    Returns:
        追踪器实例
    """
    global _tracer
    if _tracer is None:
        _tracer = Tracer(service_name=service_name, otlp_endpoint=otlp_endpoint, enabled=enabled)
    return _tracer


def get_current_trace_id() -> Optional[str]:
    """获取当前 trace_id（便捷函数）。"""
    return _trace_id_var.get()


def set_trace_id(trace_id: str) -> None:
    """设置当前 trace_id（便捷函数）。"""
    _trace_id_var.set(trace_id)
