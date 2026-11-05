"""app/errors.py — 统一错误处理与可恢复性。

建立错误分类体系：
- TransientError：可重试（网络/限流/超时）
- PermanentError：不可重试（参数/鉴权/未找到）
- StateError：状态不一致（需恢复/回滚）

统一错误响应格式：{error_code, message, retryable, details}
错误日志带 trace_id、thread_id、node_name，可追溯。
"""
from __future__ import annotations

import logging
import re
import traceback
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


logger = logging.getLogger("synapse_agent.errors")


# ============================================================================
# 错误分类
# ============================================================================

class ErrorCategory(str, Enum):
    """错误分类。"""
    TRANSIENT = "transient"      # 可重试（网络/限流/超时）
    PERMANENT = "permanent"      # 不可重试（参数/鉴权/未找到）
    STATE = "state"              # 状态不一致（需恢复/回滚）
    UNKNOWN = "unknown"          # 未知错误


class ErrorCode(str, Enum):
    """错误码。"""
    # Transient errors
    NETWORK_ERROR = "NETWORK_ERROR"
    TIMEOUT_ERROR = "TIMEOUT_ERROR"
    RATE_LIMIT_ERROR = "RATE_LIMIT_ERROR"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"

    # Permanent errors
    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    AUTHENTICATION_ERROR = "AUTHENTICATION_ERROR"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    NOT_FOUND = "NOT_FOUND"
    ALREADY_EXISTS = "ALREADY_EXISTS"
    VALIDATION_ERROR = "VALIDATION_ERROR"

    # State errors
    STATE_INCONSISTENT = "STATE_INCONSISTENT"
    CHECKPOINT_ERROR = "CHECKPOINT_ERROR"
    SESSION_ERROR = "SESSION_ERROR"

    # Unknown
    INTERNAL_ERROR = "INTERNAL_ERROR"


# ============================================================================
# 自定义异常类
# ============================================================================

class SynapseError(Exception):
    """AxiomSynapse 基础异常类。"""

    def __init__(
        self,
        message: str,
        error_code: ErrorCode = ErrorCode.INTERNAL_ERROR,
        category: ErrorCategory = ErrorCategory.UNKNOWN,
        retryable: bool = False,
        details: Optional[Dict[str, Any]] = None,
        cause: Optional[Exception] = None,
    ):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.category = category
        self.retryable = retryable
        self.details = details or {}
        self.cause = cause
        self.trace_id = str(uuid.uuid4())[:8]

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（用于 API 响应）。"""
        return {
            "error_code": self.error_code.value,
            "message": self.message,
            "category": self.category.value,
            "retryable": self.retryable,
            "details": self.details,
            "trace_id": self.trace_id,
        }

    def __str__(self) -> str:
        return f"[{self.error_code.value}] {self.message} (trace_id={self.trace_id})"


class TransientError(SynapseError):
    """可重试错误（网络/限流/超时）。"""

    def __init__(
        self,
        message: str,
        error_code: ErrorCode = ErrorCode.NETWORK_ERROR,
        details: Optional[Dict[str, Any]] = None,
        cause: Optional[Exception] = None,
        max_retries: int = 3,
        backoff_seconds: float = 1.0,
    ):
        super().__init__(
            message=message,
            error_code=error_code,
            category=ErrorCategory.TRANSIENT,
            retryable=True,
            details=details,
            cause=cause,
        )
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds


class PermanentError(SynapseError):
    """不可重试错误（参数/鉴权/未找到）。"""

    def __init__(
        self,
        message: str,
        error_code: ErrorCode = ErrorCode.INVALID_ARGUMENT,
        details: Optional[Dict[str, Any]] = None,
        cause: Optional[Exception] = None,
    ):
        super().__init__(
            message=message,
            error_code=error_code,
            category=ErrorCategory.PERMANENT,
            retryable=False,
            details=details,
            cause=cause,
        )


class StateError(SynapseError):
    """状态不一致错误（需恢复/回滚）。"""

    def __init__(
        self,
        message: str,
        error_code: ErrorCode = ErrorCode.STATE_INCONSISTENT,
        details: Optional[Dict[str, Any]] = None,
        cause: Optional[Exception] = None,
        recoverable: bool = True,
    ):
        super().__init__(
            message=message,
            error_code=error_code,
            category=ErrorCategory.STATE,
            retryable=False,
            details=details,
            cause=cause,
        )
        self.recoverable = recoverable


# ============================================================================
# 错误上下文（带 thread_id/node_name）
# ============================================================================

@dataclass
class ErrorContext:
    """错误上下文：带 trace_id、thread_id、node_name，可追溯。"""
    trace_id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    thread_id: Optional[str] = None
    node_name: Optional[str] = None
    tool_name: Optional[str] = None
    step_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "thread_id": self.thread_id,
            "node_name": self.node_name,
            "tool_name": self.tool_name,
            "step_count": self.step_count,
        }


# ============================================================================
# 错误分类器
# ============================================================================

def classify_error(exc: Exception) -> ErrorCategory:
    """将异常分类为 Transient/Permanent/State/Unknown。"""
    if isinstance(exc, SynapseError):
        return exc.category

    # 常见瞬态错误
    transient_exceptions = (
        TimeoutError,
        ConnectionError,
        ConnectionResetError,
        ConnectionRefusedError,
        OSError,  # 包含网络错误
    )
    if isinstance(exc, transient_exceptions):
        return ErrorCategory.TRANSIENT

    # 常见永久错误
    permanent_exceptions = (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        NotImplementedError,
    )
    if isinstance(exc, permanent_exceptions):
        return ErrorCategory.PERMANENT

    # 状态错误
    state_exceptions = (
        RuntimeError,
    )
    if isinstance(exc, state_exceptions):
        return ErrorCategory.STATE

    return ErrorCategory.UNKNOWN


def is_retryable(exc: Exception) -> bool:
    """判断错误是否可重试。"""
    if isinstance(exc, SynapseError):
        return exc.retryable
    return classify_error(exc) == ErrorCategory.TRANSIENT


# ============================================================================
# 错误日志
# ============================================================================

def log_error(
    exc: Exception,
    context: Optional[ErrorContext] = None,
    level: int = logging.ERROR,
    include_traceback: bool = True,
) -> None:
    """记录错误日志，带 trace_id、thread_id、node_name。"""
    ctx = context or ErrorContext()
    category = classify_error(exc)

    log_msg = (
        f"[{category.value.upper()}] {type(exc).__name__}: {exc} | "
        f"trace_id={ctx.trace_id} thread_id={ctx.thread_id} "
        f"node={ctx.node_name} tool={ctx.tool_name} step={ctx.step_count}"
    )

    if include_traceback:
        log_msg += "\n" + traceback.format_exc()

    logger.log(level, log_msg)


# ============================================================================
# 统一错误响应
# ============================================================================

def make_error_response(
    exc: Exception,
    context: Optional[ErrorContext] = None,
) -> Dict[str, Any]:
    """生成统一错误响应格式：{error_code, message, retryable, details}。"""
    ctx = context or ErrorContext()

    if isinstance(exc, SynapseError):
        response = exc.to_dict()
    else:
        category = classify_error(exc)
        response = {
            "error_code": ErrorCode.INTERNAL_ERROR.value,
            "message": str(exc),
            "category": category.value,
            "retryable": category == ErrorCategory.TRANSIENT,
            "details": {},
            "trace_id": ctx.trace_id,
        }

    # 添加上下文信息
    response["context"] = ctx.to_dict()
    return response


# ============================================================================
# 降级策略与兜底
# ============================================================================

@dataclass
class FallbackStrategy:
    """降级策略。"""
    enabled: bool = True
    max_retries: int = 3
    backoff_seconds: float = 1.0
    fallback_value: Any = None
    fallback_message: Optional[str] = None


def with_fallback(
    func,
    strategy: Optional[FallbackStrategy] = None,
    context: Optional[ErrorContext] = None,
):
    """装饰器：为函数添加降级策略与兜底。"""
    strategy = strategy or FallbackStrategy()

    def wrapper(*args, **kwargs):
        last_exc = None
        for attempt in range(strategy.max_retries + 1):
            try:
                return func(*args, **kwargs)
            except Exception as exc:
                last_exc = exc
                if not is_retryable(exc) or attempt >= strategy.max_retries:
                    break
                import time
                time.sleep(strategy.backoff_seconds * (2 ** attempt))

        # 降级兜底
        log_error(last_exc, context)
        if strategy.fallback_value is not None:
            return strategy.fallback_value
        if strategy.fallback_message is not None:
            return strategy.fallback_message
        raise last_exc

    return wrapper


# ============================================================================
# 便捷函数
# ============================================================================

def transient_error(
    message: str,
    error_code: ErrorCode = ErrorCode.NETWORK_ERROR,
    **details,
) -> TransientError:
    """创建瞬态错误。"""
    return TransientError(message=message, error_code=error_code, details=details)


def permanent_error(
    message: str,
    error_code: ErrorCode = ErrorCode.INVALID_ARGUMENT,
    **details,
) -> PermanentError:
    """创建永久错误。"""
    return PermanentError(message=message, error_code=error_code, details=details)


def state_error(
    message: str,
    error_code: ErrorCode = ErrorCode.STATE_INCONSISTENT,
    **details,
) -> StateError:
    """创建状态错误。"""
    return StateError(message=message, error_code=error_code, details=details)


def friendly_error_message(exc) -> str:
    """将技术异常翻译为用户友好的提示（2026-09-22 安全止血）。

    原则：用户看到可操作的友好提示，日志保留完整技术异常。
    入参可以是 Exception 对象或错误字符串（如 "BadRequestError: ..."）。
    """
    if isinstance(exc, Exception):
        err_text = f"{type(exc).__name__}: {exc}"
    else:
        err_text = str(exc or "")
    _low = err_text.lower()

    # 上下文过长 / token 超限
    if any(k in _low for k in ("context length", "context_length", "maximum context",
                                "token limit", "too many tokens", "context window",
                                "contextoverflow", "context overflow")):
        return "上下文过长，建议开启摘要压缩或删除早期消息后重试"
    # 限流 / 429
    # Match explicit HTTP statuses; request IDs are not status codes.
    status = getattr(exc, "status_code", None)
    if status is None:
        match = re.search(r"\b(?:http(?:/\d(?:\.\d)?)?\s+|status(?:_code)?\s*[=:]\s*)([45]\d{2})\b", _low)
        if match:
            status = int(match.group(1))
    if status is not None:
        try:
            status = int(status)
        except (TypeError, ValueError):
            status = None
    if "does not support the agent plan" in _low:
        return "当前模型不支持方舟 Plan，请在模型配置中选择套餐支持的模型"
    if any(k in _low for k in ("quota exceeded", "insufficient quota", "insufficient_quota")):
        return "模型服务额度不足，请检查套餐用量或账户余额"
    if status == 429 or (status is None and (re.fullmatch(r"429", _low.strip()) or
            any(k in _low for k in ("rate limit", "ratelimit", "too many requests")))):
        return "模型限流中，请稍后重试"
    # 认证失败 / 401
    if status == 401 or any(k in _low for k in ("authentication", "unauthorized", "invalid api key",
                                "incorrect api key", "no api key")):
        return "API Key 无效，请检查模型配置"
    # 超时
    if any(k in _low for k in ("timeout", "timed out", "apitimeouterror", "readtimeout")):
        return "模型响应超时，请检查网络或稍后重试"
    # 连接错误
    if any(k in _low for k in ("connectionerror", "connection error", "connection refused",
                                "name or service not known", "dns", "could not connect",
                                "api connection error", "proxy error")):
        return "无法连接模型服务，请检查网络、代理端口和模型接口地址，然后重试"
    # 权限/禁止
    if status == 403 or any(k in _low for k in ("forbidden", "permission denied", "access denied")):
        return "模型服务拒绝访问，请检查账号权限或 API Key 额度"
    # 模型不存在
    if status == 404 or any(k in _low for k in ("model not found", "no such model", "model does not exist")):
        return "模型不存在，请在模型配置中选择可用的模型"
    # 兜底
    return "模型调用失败，请查看日志详情"
