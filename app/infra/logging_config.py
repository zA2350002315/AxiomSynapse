"""app/logging_config.py — 统一日志格式配置（生产就绪）。"""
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

_TEXT_FORMAT = "%(asctime)s [%(levelname)s] [%(trace_id)s] %(name)s: %(message)s"
_DEFAULT_SERVICE = "axiom-synapse"

_configured: bool = False

class TraceIdFilter(logging.Filter):
    """把 contextvars 中的 trace_id 注入每条 LogRecord。"""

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
    """配置根 logger 的输出格式。"""
    global _configured
    if _configured and not force:
        return logging.getLogger()

    fmt = (fmt or os.environ.get("SA_LOG_FORMAT", "text")).strip().lower()
    level = (level or os.environ.get("SA_LOG_LEVEL", "INFO")).strip().upper()

    root = logging.getLogger()
    root.setLevel(getattr(logging, level, logging.INFO))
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
    """以带上下文字段的方式记一条日志（JSON 模式下字段进 JSON；text 模式忽略）。"""
    extra = {k: v for k, v in context.items() if v is not None}
    logger.log(level, message, extra=extra)
