import pytest
from app.infra.errors import friendly_error_message


@pytest.mark.parametrize("request_id", ["021793429230206abc", "id401xyz", "403123429"])
def test_request_id_does_not_become_http_status(request_id):
    error = "LLM HTTP 404: model not found. Request id: " + request_id
    assert friendly_error_message(error) == "模型不存在，请在模型配置中选择可用的模型"


def test_plan_incompatibility_is_actionable():
    error = ("NonRetryableError: LLMError: LLM HTTP 404: "
             "The requested model does not support the agent plan feature. "
             "Request id: 021793429230206abc")
    assert "不支持方舟 Plan" in friendly_error_message(error)


@pytest.mark.parametrize("error", ["LLM HTTP 429: busy", "status=429", "status_code: 429", "RateLimitError: busy", "429"])
def test_real_rate_limits(error):
    assert friendly_error_message(error) == "模型限流中，请稍后重试"


@pytest.mark.parametrize("code,expected", [(401,"API Key 无效"),(403,"拒绝访问"),(404,"模型不存在")])
def test_explicit_status_beats_rate_limit_words(code, expected):
    assert expected in friendly_error_message(f"LLM HTTP {code}: see rate limit docs; id=429xyz")


def test_quota_is_distinct_from_transient_rate_limit():
    assert "额度不足" in friendly_error_message("LLM HTTP 429: insufficient_quota")


def test_exception_status_is_used():
    error = RuntimeError("request id=429xyz")
    error.status_code = 401
    assert "API Key 无效" in friendly_error_message(error)
