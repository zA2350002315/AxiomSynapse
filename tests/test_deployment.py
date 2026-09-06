"""tests/test_deployment.py — 生产部署套件单元测试。"""
import pytest
import asyncio
import time
from app.health import HealthChecker, HealthStatus, get_health_checker, setup_default_health_checks
from app.metrics import MetricsCollector, measure_time, get_metrics_collector, PROMETHEUS_AVAILABLE
from app.graceful_shutdown import GracefulShutdownManager, ShutdownConfig, get_shutdown_manager


# ============================================================================
# HealthChecker 测试
# ============================================================================

class TestHealthChecker:
    """健康检查器测试。"""

    def test_create_checker(self):
        """测试创建健康检查器。"""
        checker = HealthChecker(version="1.0.0")
        assert checker.version == "1.0.0"

    def test_add_liveness_check(self):
        """测试添加存活检查。"""
        checker = HealthChecker()
        checker.add_liveness_check("test", lambda: True)
        assert "test" in checker._liveness_checks

    def test_add_readiness_check(self):
        """测试添加就绪检查。"""
        checker = HealthChecker()
        checker.add_readiness_check("test", lambda: True)
        assert "test" in checker._readiness_checks

    def test_check_liveness_healthy(self):
        """测试存活检查（健康）。"""
        checker = HealthChecker()
        checker.add_liveness_check("test", lambda: True)
        status = checker.check_liveness()
        assert status.status == "healthy"
        assert status.checks["test"]["status"] == "healthy"

    def test_check_liveness_unhealthy(self):
        """测试存活检查（不健康）。"""
        checker = HealthChecker()
        checker.add_liveness_check("test", lambda: False)
        status = checker.check_liveness()
        assert status.status == "unhealthy"
        assert status.checks["test"]["status"] == "unhealthy"

    def test_check_liveness_with_exception(self):
        """测试存活检查（异常）。"""
        checker = HealthChecker()
        def _fail():
            raise RuntimeError("test error")
        checker.add_liveness_check("test", _fail)
        status = checker.check_liveness()
        assert status.status == "unhealthy"
        assert status.checks["test"]["status"] == "error"

    def test_check_readiness_ready(self):
        """测试就绪检查（就绪）。"""
        checker = HealthChecker()
        checker.add_readiness_check("test", lambda: True)
        status = checker.check_readiness()
        assert status.status == "healthy"
        assert "uptime" in status.checks

    def test_check_readiness_not_ready(self):
        """测试就绪检查（未就绪）。"""
        checker = HealthChecker()
        checker.add_readiness_check("test", lambda: False)
        status = checker.check_readiness()
        assert status.status == "degraded"

    def test_health_status_to_dict(self):
        """测试健康状态转字典。"""
        status = HealthStatus(status="healthy", version="1.0.0")
        d = status.to_dict()
        assert d["status"] == "healthy"
        assert d["version"] == "1.0.0"
        assert "timestamp" in d

    def test_get_health_checker_singleton(self):
        """测试全局健康检查器单例。"""
        checker1 = get_health_checker()
        checker2 = get_health_checker()
        assert checker1 is checker2

    def test_setup_default_health_checks(self):
        """测试设置默认健康检查。"""
        checker = HealthChecker()
        setup_default_health_checks(checker)
        assert "process" in checker._liveness_checks


# ============================================================================
# MetricsCollector 测试
# ============================================================================

class TestMetricsCollector:
    """指标收集器测试。"""

    def test_create_collector(self):
        """测试创建指标收集器。"""
        collector = MetricsCollector(enable_prometheus=False)
        assert collector.enable_prometheus is False

    def test_record_request(self):
        """测试记录请求。"""
        collector = MetricsCollector(enable_prometheus=False)
        collector.record_request("/test", "GET", 200, 0.1)
        assert collector._internal_stats["requests"] == 1

    def test_record_error_request(self):
        """测试记录错误请求。"""
        collector = MetricsCollector(enable_prometheus=False)
        collector.record_request("/test", "GET", 500, 0.1)
        assert collector._internal_stats["errors"] == 1

    def test_record_error(self):
        """测试记录错误。"""
        collector = MetricsCollector(enable_prometheus=False)
        collector.record_error("/test", "RuntimeError")
        # 不启用 Prometheus 时不报错即可

    def test_record_llm_call(self):
        """测试记录 LLM 调用。"""
        collector = MetricsCollector(enable_prometheus=False)
        collector.record_llm_call(
            model="test-model",
            status="success",
            duration=1.0,
            prompt_tokens=100,
            completion_tokens=50,
            cost=0.001,
        )
        assert collector._internal_stats["llm_calls"] == 1
        assert collector._internal_stats["total_tokens"] == 150
        assert collector._internal_stats["total_cost"] == 0.001

    def test_record_tool_call(self):
        """测试记录工具调用。"""
        collector = MetricsCollector(enable_prometheus=False)
        collector.record_tool_call("test_tool", "success", 0.5)
        assert collector._internal_stats["tool_calls"] == 1

    def test_set_active_sessions(self):
        """测试设置活跃会话数。"""
        collector = MetricsCollector(enable_prometheus=False)
        collector.set_active_sessions(10)
        # 不启用 Prometheus 时不报错即可

    def test_set_queue_depth(self):
        """测试设置队列深度。"""
        collector = MetricsCollector(enable_prometheus=False)
        collector.set_queue_depth("test", 5)
        # 不启用 Prometheus 时不报错即可

    def test_get_internal_stats(self):
        """测试获取内部统计。"""
        collector = MetricsCollector(enable_prometheus=False)
        collector.record_request("/test", "GET", 200, 0.1)
        stats = collector.get_internal_stats()
        assert stats["requests"] == 1

    def test_generate_metrics_disabled(self):
        """测试生成指标（Prometheus 禁用）。"""
        collector = MetricsCollector(enable_prometheus=False)
        data, content_type = collector.generate_metrics()
        assert isinstance(data, bytes)
        assert content_type == "text/plain"

    def test_measure_time_context_manager(self):
        """测试测量时间上下文管理器。"""
        with measure_time() as t:
            time.sleep(0.01)
        assert t["duration"] >= 0.01

    def test_get_metrics_collector_singleton(self):
        """测试全局指标收集器单例。"""
        collector1 = get_metrics_collector(enable_prometheus=False)
        collector2 = get_metrics_collector(enable_prometheus=False)
        assert collector1 is collector2


# ============================================================================
# GracefulShutdownManager 测试
# ============================================================================

class TestGracefulShutdownManager:
    """优雅停机管理器测试。"""

    def test_create_manager(self):
        """测试创建停机管理器。"""
        config = ShutdownConfig(timeout=5.0)
        manager = GracefulShutdownManager(config=config)
        assert manager.config.timeout == 5.0
        assert manager.is_shutting_down is False

    def test_register_shutdown_callback(self):
        """测试注册停机回调。"""
        manager = GracefulShutdownManager()
        manager.register_shutdown_callback(lambda: None)
        assert len(manager._shutdown_callbacks) == 1

    def test_register_async_shutdown_callback(self):
        """测试注册异步停机回调。"""
        manager = GracefulShutdownManager()
        async def _callback():
            pass
        manager.register_async_shutdown_callback(_callback)
        assert len(manager._async_shutdown_callbacks) == 1

    def test_register_active_task(self):
        """测试注册进行中任务。"""
        async def _test():
            manager = GracefulShutdownManager()
            task = asyncio.Future()
            manager.register_active_task(task)
            assert len(manager._active_tasks) == 1
            manager.unregister_active_task(task)
            assert len(manager._active_tasks) == 0
        asyncio.run(_test())

    def test_wait_for_active_tasks_empty(self):
        """测试等待进行中任务（空）。"""
        manager = GracefulShutdownManager()
        result = asyncio.run(manager.wait_for_active_tasks())
        assert result is True

    def test_execute_shutdown_callbacks(self):
        """测试执行停机回调。"""
        manager = GracefulShutdownManager()
        called = []
        manager.register_shutdown_callback(lambda: called.append("sync"))
        asyncio.run(manager.execute_shutdown_callbacks())
        assert "sync" in called

    def test_shutdown_config_defaults(self):
        """测试停机配置默认值。"""
        config = ShutdownConfig()
        assert config.timeout == 30.0
        assert config.check_interval == 0.5
        assert config.force_exit_on_timeout is True

    def test_get_shutdown_manager_singleton(self):
        """测试全局停机管理器单例。"""
        manager1 = get_shutdown_manager()
        manager2 = get_shutdown_manager()
        assert manager1 is manager2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
