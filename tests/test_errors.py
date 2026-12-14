"""tests/test_errors.py — 错误处理与可恢复性单元测试。"""
import asyncio
import pytest
from app.infra.errors import (
    SynapseError, TransientError, PermanentError, StateError,
    ErrorCategory, ErrorCode, ErrorContext,
    classify_error, is_retryable, make_error_response,
    transient_error, permanent_error, state_error,
    FallbackStrategy, with_fallback,
)


def run(coro):
    return asyncio.run(coro)


# ============================================================================
# 错误分类测试
# ============================================================================

class TestErrorClassification:
    """错误分类测试。"""

    def test_transient_error_classification(self):
        """测试瞬态错误分类。"""
        e = TransientError("timeout")
        assert e.category == ErrorCategory.TRANSIENT
        assert e.retryable is True

    def test_permanent_error_classification(self):
        """测试永久错误分类。"""
        e = PermanentError("invalid argument")
        assert e.category == ErrorCategory.PERMANENT
        assert e.retryable is False

    def test_state_error_classification(self):
        """测试状态错误分类。"""
        e = StateError("state inconsistent")
        assert e.category == ErrorCategory.STATE
        assert e.retryable is False

    def test_classify_builtin_exceptions(self):
        """测试内置异常分类。"""
        assert classify_error(TimeoutError()) == ErrorCategory.TRANSIENT
        assert classify_error(ConnectionError()) == ErrorCategory.TRANSIENT
        assert classify_error(ValueError()) == ErrorCategory.PERMANENT
        assert classify_error(TypeError()) == ErrorCategory.PERMANENT
        assert classify_error(RuntimeError()) == ErrorCategory.STATE

    def test_is_retryable(self):
        """测试可重试判断。"""
        assert is_retryable(TransientError("retry")) is True
        assert is_retryable(PermanentError("no retry")) is False
        assert is_retryable(TimeoutError()) is True
        assert is_retryable(ValueError()) is False


# ============================================================================
# 错误码测试
# ============================================================================

class TestErrorCodes:
    """错误码测试。"""

    def test_transient_error_codes(self):
        """测试瞬态错误码。"""
        assert ErrorCode.NETWORK_ERROR.value == "NETWORK_ERROR"
        assert ErrorCode.TIMEOUT_ERROR.value == "TIMEOUT_ERROR"
        assert ErrorCode.RATE_LIMIT_ERROR.value == "RATE_LIMIT_ERROR"

    def test_permanent_error_codes(self):
        """测试永久错误码。"""
        assert ErrorCode.INVALID_ARGUMENT.value == "INVALID_ARGUMENT"
        assert ErrorCode.AUTHENTICATION_ERROR.value == "AUTHENTICATION_ERROR"
        assert ErrorCode.NOT_FOUND.value == "NOT_FOUND"

    def test_state_error_codes(self):
        """测试状态错误码。"""
        assert ErrorCode.STATE_INCONSISTENT.value == "STATE_INCONSISTENT"
        assert ErrorCode.CHECKPOINT_ERROR.value == "CHECKPOINT_ERROR"


# ============================================================================
# 错误上下文测试
# ============================================================================

class TestErrorContext:
    """错误上下文测试。"""

    def test_create_context(self):
        """测试创建错误上下文。"""
        ctx = ErrorContext(
            thread_id="test-123",
            node_name="llm_node",
            tool_name="http_get",
            step_count=5,
        )
        assert ctx.thread_id == "test-123"
        assert ctx.node_name == "llm_node"
        assert ctx.tool_name == "http_get"
        assert ctx.step_count == 5
        assert len(ctx.trace_id) == 8

    def test_context_to_dict(self):
        """测试上下文转字典。"""
        ctx = ErrorContext(thread_id="test", node_name="node")
        d = ctx.to_dict()
        assert "trace_id" in d
        assert "thread_id" in d
        assert "node_name" in d
        assert d["thread_id"] == "test"
        assert d["node_name"] == "node"


# ============================================================================
# 统一错误响应测试
# ============================================================================

class TestErrorResponse:
    """统一错误响应测试。"""

    def test_synapse_error_response(self):
        """测试 SynapseError 错误响应。"""
        e = TransientError("timeout", ErrorCode.TIMEOUT_ERROR)
        resp = make_error_response(e)
        assert resp["error_code"] == "TIMEOUT_ERROR"
        assert resp["message"] == "timeout"
        assert resp["category"] == "transient"
        assert resp["retryable"] is True
        assert "trace_id" in resp
        assert "context" in resp

    def test_builtin_exception_response(self):
        """测试内置异常错误响应。"""
        e = ValueError("invalid input")
        resp = make_error_response(e)
        assert resp["error_code"] == "INTERNAL_ERROR"
        assert resp["message"] == "invalid input"
        assert resp["category"] == "permanent"
        assert resp["retryable"] is False

    def test_error_response_with_context(self):
        """测试带上下文的错误响应。"""
        e = TransientError("timeout")
        ctx = ErrorContext(thread_id="test", node_name="llm_node")
        resp = make_error_response(e, ctx)
        assert resp["context"]["thread_id"] == "test"
        assert resp["context"]["node_name"] == "llm_node"


# ============================================================================
# 便捷函数测试
# ============================================================================

class TestHelperFunctions:
    """便捷函数测试。"""

    def test_transient_error_helper(self):
        """测试 transient_error 便捷函数。"""
        e = transient_error("network down", ErrorCode.NETWORK_ERROR)
        assert isinstance(e, TransientError)
        assert e.error_code == ErrorCode.NETWORK_ERROR
        assert e.retryable is True

    def test_permanent_error_helper(self):
        """测试 permanent_error 便捷函数。"""
        e = permanent_error("bad input", ErrorCode.INVALID_ARGUMENT)
        assert isinstance(e, PermanentError)
        assert e.error_code == ErrorCode.INVALID_ARGUMENT
        assert e.retryable is False

    def test_state_error_helper(self):
        """测试 state_error 便捷函数。"""
        e = state_error("inconsistent", ErrorCode.STATE_INCONSISTENT)
        assert isinstance(e, StateError)
        assert e.error_code == ErrorCode.STATE_INCONSISTENT
        assert e.recoverable is True


# ============================================================================
# 降级策略测试
# ============================================================================

class TestFallbackStrategy:
    """降级策略测试。"""

    def test_fallback_strategy_defaults(self):
        """测试降级策略默认值。"""
        strategy = FallbackStrategy()
        assert strategy.enabled is True
        assert strategy.max_retries == 3
        assert strategy.backoff_seconds == 1.0
        assert strategy.fallback_value is None

    def test_with_fallback_success(self):
        """测试降级策略成功。"""
        call_count = {"count": 0}

        def func():
            call_count["count"] += 1
            return "success"

        wrapped = with_fallback(func, FallbackStrategy(max_retries=0))
        result = wrapped()
        assert result == "success"
        assert call_count["count"] == 1

    def test_with_fallback_with_value(self):
        """测试降级策略返回兜底值。"""
        def func():
            raise TimeoutError("timeout")

        strategy = FallbackStrategy(
            max_retries=0,
            fallback_value="fallback",
        )
        wrapped = with_fallback(func, strategy)
        result = wrapped()
        assert result == "fallback"

    def test_with_fallback_with_message(self):
        """测试降级策略返回兜底消息。"""
        def func():
            raise ValueError("invalid")

        strategy = FallbackStrategy(
            max_retries=0,
            fallback_message="default message",
        )
        wrapped = with_fallback(func, strategy)
        result = wrapped()
        assert result == "default message"

    def test_with_fallback_raises(self):
        """测试降级策略无兜底时抛出异常。"""
        def func():
            raise ValueError("invalid")

        strategy = FallbackStrategy(max_retries=0)
        wrapped = with_fallback(func, strategy)
        with pytest.raises(ValueError):
            wrapped()


# ============================================================================
# SynapseError 测试
# ============================================================================

class TestSynapseError:
    """SynapseError 基础测试。"""

    def test_create_error(self):
        """测试创建错误。"""
        e = SynapseError("test error")
        assert e.message == "test error"
        assert e.error_code == ErrorCode.INTERNAL_ERROR
        assert e.category == ErrorCategory.UNKNOWN
        assert e.retryable is False
        assert len(e.trace_id) == 8
        # str(e) 包含格式化信息
        assert "test error" in str(e)

    def test_error_to_dict(self):
        """测试错误转字典。"""
        e = SynapseError(
            "test error",
            error_code=ErrorCode.TIMEOUT_ERROR,
            category=ErrorCategory.TRANSIENT,
            retryable=True,
            details={"key": "value"},
        )
        d = e.to_dict()
        assert d["error_code"] == "TIMEOUT_ERROR"
        assert d["message"] == "test error"
        assert d["category"] == "transient"
        assert d["retryable"] is True
        assert d["details"] == {"key": "value"}
        assert "trace_id" in d

    def test_error_with_cause(self):
        """测试带原因的错误。"""
        cause = ValueError("root cause")
        e = SynapseError("wrapper", cause=cause)
        assert e.cause is cause


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
