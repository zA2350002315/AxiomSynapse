"""LLM 调用可靠性测试：指数退避重试（429/5xx/网络错误重试；4xx 不重试）。

离线：用可配置失败序列的 FakeAdapter，不发起真实网络请求。
"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from synapse_agent.core import LLMError, NonRetryableError  # noqa: E402
from synapse_agent.llm import (  # noqa: E402
    BaseLLMAdapter,
    LLMRouter,
    LLMResult,
    _is_retryable_llm_error,
    _parse_retry_after,
)


class FakeAdapter(BaseLLMAdapter):
    """按给定失败序列抛 LLMError，然后成功。"""

    model = "fake"

    def __init__(self, failures: list = None, stream_failures: list = None):
        self.failures = list(failures or [])
        self.stream_failures = list(stream_failures or [])
        self.calls = 0
        self.stream_calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if self.failures:
            raise LLMError(self.failures.pop(0))
        return LLMResult(content="ok", model="fake")

    async def stream_chat(self, messages, on_token=None, **kwargs):
        self.stream_calls += 1
        if self.stream_failures:
            raise LLMError(self.stream_failures.pop(0))
        return LLMResult(content="stream-ok", model="fake")


@pytest.fixture
def router():
    r = LLMRouter()
    r.register("fake", FakeAdapter())
    return r


def test_retryable_classification():
    assert _is_retryable_llm_error(LLMError("LLM HTTP 429: too many"))
    assert _is_retryable_llm_error(LLMError("LLM HTTP 500: boom"))
    assert _is_retryable_llm_error(LLMError("LLM HTTP 503: unavailable"))
    assert _is_retryable_llm_error(LLMError("LLM network error: timeout"))
    assert not _is_retryable_llm_error(LLMError("LLM HTTP 400: bad request"))
    assert not _is_retryable_llm_error(LLMError("LLM HTTP 401: unauthorized"))
    assert not _is_retryable_llm_error(LLMError("No adapter registered for model 'x'"))


def test_parse_retry_after():
    assert _parse_retry_after("LLM HTTP 429 (Retry-After: 3): ...") == 3.0
    assert _parse_retry_after("LLM HTTP 500: boom") is None


def test_429_retry_then_success():
    r = LLMRouter()
    a = FakeAdapter(failures=["LLM HTTP 429: rate limited"])
    r.register("fake", a)
    result = asyncio.run(r.chat([{"role": "user", "content": "hi"}], model="fake", retries=3))
    assert result.content == "ok"
    assert a.calls == 2  # 失败 1 次 + 成功 1 次


def test_500_retry_then_success():
    r = LLMRouter()
    a = FakeAdapter(failures=["LLM HTTP 502: bad gateway"])
    r.register("fake", a)
    asyncio.run(r.chat([], model="fake"))
    assert a.calls == 2


def test_4xx_no_retry():
    r = LLMRouter()
    a = FakeAdapter(failures=["LLM HTTP 400: bad request"])
    r.register("fake", a)
    # 4xx 为明确不可重试错误 → 升级抛 NonRetryableError（不重试）
    with pytest.raises(NonRetryableError, match="400"):
        asyncio.run(r.chat([], model="fake"))
    assert a.calls == 1  # 不重试


def test_retries_exhausted():
    r = LLMRouter()
    a = FakeAdapter(failures=["LLM HTTP 429: x"] * 4)  # 3 次重试都失败
    r.register("fake", a)
    with pytest.raises(LLMError, match="429"):
        asyncio.run(r.chat([], model="fake", retries=3))
    assert a.calls == 4


def test_exponential_backoff_delays(monkeypatch):
    """指数退避：0.5 → 1 → 2 秒（按 sleep 调用记录验证，不等真实时间）。"""
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr("synapse_agent.llm.asyncio.sleep", fake_sleep)
    r = LLMRouter()
    a = FakeAdapter(failures=["LLM HTTP 429: x"] * 4)
    r.register("fake", a)
    with pytest.raises(LLMError):
        asyncio.run(r.chat([], model="fake", retries=3))
    assert sleeps == [0.5, 1.0, 2.0]  # 指数退避


def test_retry_after_respected(monkeypatch):
    """429 带 Retry-After → 首次等待用 Retry-After 而非基础延迟。"""
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr("synapse_agent.llm.asyncio.sleep", fake_sleep)
    r = LLMRouter()
    a = FakeAdapter(failures=["LLM HTTP 429 (Retry-After: 7): slow down"])
    r.register("fake", a)
    asyncio.run(r.chat([], model="fake"))
    assert sleeps == [7.0]  # 尊重 Retry-After


def test_stream_chat_retry():
    r = LLMRouter()
    a = FakeAdapter(stream_failures=["LLM HTTP 503: unavailable"])
    r.register("fake", a)
    result = asyncio.run(r.stream_chat([], model="fake"))
    assert result.content == "stream-ok"
    assert a.stream_calls == 2
