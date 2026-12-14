"""app/logging_config.py — 统一日志格式配置（生产就绪）。

通过环境变量切换输出格式：
- ``SA_LOG_FORMAT=text``（默认）：人类可读格式 ``%(asctime)s [%(levelname)s] %(name)s: %(message)s``
- ``SA_LOG_FORMAT=json``：JSON 格式（复用 ``app.structured_logging.JSONFormatter``），
  包含 timestamp / level / logger / message / service 及上下文字段。

级别由 ``SA_LOG_LEVEL`` 控制（默认 INFO）。

在 ``app.bootstrap.init()`` 早期调用一次，避免重复挂 handler。
"""
from __future__ import annotations

from contextvars import ContextVar
import json
import logging
import os
import sys
import time
from typing import Optional

_TRACE_ID: ContextVar[str] = ContextVar("trace_id", default="")


def get_current_trace_id() -> str:
    return _TRACE_ID.get()


def set_trace_id(value: str):
    return _TRACE_ID.set(value or "")


class _JSONFormatter(logging.Formatter):
    def __init__(self, service_name: str = "axiom-synapse"):
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "service": self.service_name,
            "trace_id": get_current_trace_id() or "-",
        }
        _std = {"name", "msg", "args", "levelname", "levelno", "pathname", "filename",
                "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
                "created", "msecs", "relativeCreated", "thread", "threadName",
                "processName", "process", "message", "asctime", "trace_id", "taskName"}
        for k, v in record.__dict__.items():
            if k not in _std and not k.startswith("_"):
                payload[k] = v
        return json.dumps(payload, ensure_ascii=False, default=str)

# 与 app/structured_logging.py 默认 text 格式保持一致；
# 注入 trace_id 字段（由 TraceIdFilter 从 contextvars 填充，未设置时为 "-"）
_TEXT_FORMAT = "%(asctime)s [%(levelname)s] [%(trace_id)s] %(name)s: %(message)s"
_DEFAULT_SERVICE = "axiom-synapse"

# 防止重复配置导致 root logger 挂多个 handler
_configured: bool = False


class TraceIdFilter(logging.Filter):
    """把 contextvars 中的 trace_id 注入每条 LogRecord。

    日志格式中引用 ``%(trace_id)s`` 时由本过滤器填充；未设置 trace_id 的
    上下文（如启动阶段、后台线程）回退为 ``-``。JSONFormatter 直接读
    ``app.tracing.get_current_trace_id()``，不依赖本过滤器。
    """

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 - logging API 约定
        record.trace_id = get_current_trace_id() or "-"
        return True


def setup_service_logging(
    level: Optional[str] = None,
    fmt: Optional[str] = None,
    service_name: str = _DEFAULT_SERVICE,
    *,
    force: bool = False,
) -> logging.Logger:
    """配置根 logger 的输出格式。

    Args:
        level: 日志级别（None 时读 SA_LOG_LEVEL，默认 INFO）
        fmt: ``text`` / ``json``（None 时读 SA_LOG_FORMAT，默认 text）
        service_name: JSON 日志中的 service 字段
        force: 强制重新配置（忽略已配置标记）

    Returns:
        配置好的根 logger
    """
    global _configured
    if _configured and not force:
        return logging.getLogger()

    fmt = (fmt or os.environ.get("SA_LOG_FORMAT", "text")).strip().lower()
    level = (level or os.environ.get("SA_LOG_LEVEL", "INFO")).strip().upper()

    root = logging.getLogger()
    root.setLevel(getattr(logging, level, logging.INFO))
    # 清掉既有 handler，避免重复输出
    for h in list(root.handlers):
        root.removeHandler(h)

    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(TraceIdFilter())
    if fmt == "json":
        handler.setFormatter(_JSONFormatter(service_name=service_name))
    else:
        handler.setFormatter(logging.Formatter(_TEXT_FORMAT))
    root.addHandler(handler)

    _configured = True
    return root


def log_with_context(logger: logging.Logger, level: int, message: str, **context) -> None:
    """以带上下文字段的方式记一条日志（JSON 模式下字段进 JSON；text 模式忽略）。

    用法::
        log_with_context(logger, logging.INFO, "llm called", model="deepseek-v4",
                         session_id="abc123")
    """
    extra = {k: v for k, v in context.items() if v is not None}
    logger.log(level, message, extra=extra)
