"""tests/test_logging_config.py — 统一日志格式（text / JSON）。"""
import json
import logging

from app.infra import logging_config as lc
from app.infra.logging_config import _JSONFormatter as JSONFormatter


def _restore_root():
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    lc._configured = False


def test_text_format_default(monkeypatch):
    monkeypatch.setenv("SA_LOG_FORMAT", "text")
    monkeypatch.setenv("SA_LOG_LEVEL", "INFO")
    lc._configured = False
    try:
        root = lc.setup_service_logging(force=True)
        assert len(root.handlers) >= 1
        h = root.handlers[-1]
        # text 模式不应是 JSONFormatter
        assert not isinstance(h.formatter, JSONFormatter)
    finally:
        _restore_root()


def test_json_format(monkeypatch):
    monkeypatch.setenv("SA_LOG_FORMAT", "json")
    monkeypatch.setenv("SA_LOG_LEVEL", "INFO")
    lc._configured = False
    try:
        root = lc.setup_service_logging(force=True)
        h = root.handlers[-1]
        assert isinstance(h.formatter, JSONFormatter)
    finally:
        _restore_root()


def test_json_required_fields():
    """JSON 日志必须包含 timestamp/level/logger/message/service。"""
    fmt = JSONFormatter("axiom-synapse")
    rec = logging.LogRecord("test.logger", logging.INFO, __file__, 10,
                             "hello world", None, None)
    out = json.loads(fmt.format(rec))
    assert out["level"] == "INFO"
    assert out["logger"] == "test.logger"
    assert out["message"] == "hello world"
    assert out["service"] == "axiom-synapse"
    assert "timestamp" in out


def test_json_context_fields():
    """关键路径上下文字段（model / request_id / tool_name）应进入 JSON。"""
    fmt = JSONFormatter("axiom-synapse")
    rec = logging.LogRecord("test.llm", logging.INFO, __file__, 11,
                           "llm called", None, None)
    rec.model = "deepseek-v4"
    rec.request_id = "abc123"
    rec.tool_name = "read_file"
    out = json.loads(fmt.format(rec))
    assert out["model"] == "deepseek-v4"
    assert out["request_id"] == "abc123"
    assert out["tool_name"] == "read_file"
