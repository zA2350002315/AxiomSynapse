"""app/structured_logging.py — 结构化日志。

提供 JSON 格式日志，带 trace_id/thread_id/node_name/tool_name。
"""
from __future__ import annotations

import json
import logging
import sys
import time
from typing import Any, Dict, Optional

from app.tracing import get_current_trace_id


# ============================================================================
# JSON 日志格式化器
# ============================================================================

class JSONFormatter(logging.Formatter):
    """JSON 格式日志格式化器。

    输出结构化 JSON 日志，包含时间、级别、消息、trace_id 等字段。
    """

    def __init__(self, service_name: str = "axiom-synapse"):
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        """格式化日志记录为 JSON。"""
        log_entry = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "service": self.service_name,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": get_current_trace_id(),
        }

        # 添加额外字段
        if hasattr(record, "thread_id"):
            log_entry["thread_id"] = record.thread_id
        if hasattr(record, "node_name"):
            log_entry["node_name"] = record.node_name
        if hasattr(record, "tool_name"):
            log_entry["tool_name"] = record.tool_name
        if hasattr(record, "user_id"):
            log_entry["user_id"] = record.user_id
        # 关键路径上下文注入（LLM 调用 model/session_id、API 请求 request_id）
        if hasattr(record, "model"):
            log_entry["model"] = record.model
        if hasattr(record, "session_id"):
            log_entry["session_id"] = record.session_id
        if hasattr(record, "request_id"):
            log_entry["request_id"] = record.request_id
        if hasattr(record, "extra_fields"):
            log_entry.update(record.extra_fields)

        # 异常信息
        if record.exc_info:
            log_entry["exception"] = self.formatException(record.exc_info)

        return json.dumps(log_entry, ensure_ascii=False)


# ============================================================================
# 上下文日志适配器
# ============================================================================

class ContextLogger:
    """带上下文的日志适配器。

    自动添加 trace_id/thread_id/node_name 等上下文字段。
    """

    def __init__(self, logger: logging.Logger, **context):
        """初始化上下文日志适配器。

        Args:
            logger: 底层 logger
            **context: 上下文字段
        """
        self.logger = logger
        self.context = context

    def _log(self, level: int, message: str, **kwargs):
        """记录日志。"""
        extra = {"extra_fields": {}}

        # 添加上下文字段
        extra["extra_fields"].update(self.context)

        # 添加额外字段
        if "extra" in kwargs:
            extra["extra_fields"].update(kwargs.pop("extra"))

        # 添加特定字段
        for key in ["thread_id", "node_name", "tool_name", "user_id"]:
            if key in kwargs:
                extra[key] = kwargs.pop(key)

        self.logger.log(level, message, extra=extra, **kwargs)

    def debug(self, message: str, **kwargs):
        self._log(logging.DEBUG, message, **kwargs)

    def info(self, message: str, **kwargs):
        self._log(logging.INFO, message, **kwargs)

    def warning(self, message: str, **kwargs):
        self._log(logging.WARNING, message, **kwargs)

    def error(self, message: str, **kwargs):
        self._log(logging.ERROR, message, **kwargs)

    def critical(self, message: str, **kwargs):
        self._log(logging.CRITICAL, message, **kwargs)

    def exception(self, message: str, **kwargs):
        kwargs["exc_info"] = True
        self._log(logging.ERROR, message, **kwargs)

    def bind(self, **context) -> "ContextLogger":
        """绑定新的上下文字段，返回新的 ContextLogger。"""
        new_context = dict(self.context)
        new_context.update(context)
        return ContextLogger(self.logger, **new_context)


# ============================================================================
# 日志配置
# ============================================================================

def setup_logging(
    level: str = "INFO",
    json_format: bool = True,
    service_name: str = "axiom-synapse",
    log_file: Optional[str] = None,
) -> logging.Logger:
    """配置日志系统。

    Args:
        level: 日志级别
        json_format: 是否使用 JSON 格式
        service_name: 服务名称
        log_file: 日志文件路径（None=只输出到控制台）

    Returns:
        根 logger
    """
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    # 清除已有 handler
    root_logger.handlers.clear()

    # 控制台 handler
    console_handler = logging.StreamHandler(sys.stdout)
    if json_format:
        console_handler.setFormatter(JSONFormatter(service_name=service_name))
    else:
        console_handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
    root_logger.addHandler(console_handler)

    # 文件 handler
    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        if json_format:
            file_handler.setFormatter(JSONFormatter(service_name=service_name))
        else:
            file_handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
            )
        root_logger.addHandler(file_handler)

    return root_logger


def get_logger(name: str, **context) -> ContextLogger:
    """获取带上下文的 logger。

    Args:
        name: logger 名称
        **context: 上下文字段

    Returns:
        ContextLogger 实例
    """
    logger = logging.getLogger(name)
    return ContextLogger(logger, **context)
