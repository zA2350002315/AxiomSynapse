"""tests/test_metrics.py — Prometheus 指标定义与记录函数。"""
from app import metrics as m


def test_new_metrics_defined():
    """任务3 要求的新指标必须存在。"""
    assert hasattr(m, "SESSIONS_TOTAL")
    assert hasattr(m, "MESSAGES_TOTAL")
    assert hasattr(m, "AGENT_ERRORS_TOTAL")


def test_record_helpers_safe():
    """记录函数在 prometheus 可用时不应抛异常。"""
    m.record_llm_call("deepseek-v4", "success", 0.12,
                      {"prompt_tokens": 10, "completion_tokens": 5})
    m.record_llm_call("deepseek-v4", "error", 0.2, None)
    m.record_tool_call("read_file", "success", 0.03)
    m.record_http_request("/api/chat", "POST", 200, 0.5)
    m.record_message("user")
    m.record_session_created()
    m.record_agent_error("timeout")


def test_generate_metrics_contains_names():
    # 不依赖全局单例（其它测试可能以 enable_prometheus=False 缓存它），
    # 直接构造一个全新 collector，避免测试间全局状态污染。
    collector = m.MetricsCollector(enable_prometheus=True)
    body, ctype = collector.generate_metrics()
    assert isinstance(body, bytes)
    text = body.decode("utf-8")
    if not m.PROMETHEUS_AVAILABLE:
        return  # 未安装 prometheus_client 时静默跳过内容断言
    assert "synapse_agent_llm_calls_total" in text
    assert "synapse_agent_tool_calls_total" in text
    assert "synapse_agent_requests_total" in text
    assert "synapse_agent_sessions_total" in text
    assert "synapse_agent_messages_total" in text
    assert "synapse_agent_agent_errors_total" in text


def test_collector_internal_stats():
    c = m.MetricsCollector(enable_prometheus=False)
    c.record_request("/x", "GET", 200, 0.1)
    c.record_llm_call("m", "success", 0.1, prompt_tokens=10, completion_tokens=5)
    c.record_tool_call("t", "success", 0.1)
    stats = c.get_internal_stats()
    assert stats["requests"] == 1
    assert stats["llm_calls"] == 1
    assert stats["tool_calls"] == 1
    assert stats["total_tokens"] == 15
