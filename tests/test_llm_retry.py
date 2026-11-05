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


def test_retry_after_header_survives_adapter_wrapping(monkeypatch):
    sleeps = []
    async def fake_sleep(s):
        sleeps.append(s)
    monkeypatch.setattr("synapse_agent.llm.asyncio.sleep", fake_sleep)
    class RateLimitError(Exception):
        status_code = 429
        headers = {"Retry-After": "12"}
    class HeaderAdapter(FakeAdapter):
        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                try:
                    raise RateLimitError("limited")
                except RateLimitError as exc:
                    raise LLMError("LLM HTTP 429: limited") from exc
            return LLMResult(content="ok", model="fake")
    router = LLMRouter()
    router.register("fake", HeaderAdapter())
    asyncio.run(router.chat([]))
    assert sleeps == [12.0]


def test_stream_chat_retry():
    r = LLMRouter()
    a = FakeAdapter(stream_failures=["LLM HTTP 503: unavailable"])
    r.register("fake", a)
    result = asyncio.run(r.stream_chat([], model="fake"))
    assert result.content == "stream-ok"
    assert a.stream_calls == 2


# ---------------------------------------------------------------------------
# 重试加固（2026-09-05 审查）：结构化可重试判定 / Retry-After 独立上限 /
# 400 诊断落盘需显式开启
# ---------------------------------------------------------------------------
def _raised_with_status(code: int, msg: str = "boom") -> LLMError:
    """模拟适配器的真实抛出形态：``raise LLMError(...) from <litellm 异常>``。

    litellm 异常自带结构化 status_code，判定应优先读它而非匹配文案。
    """
    class _LitellmError(Exception):
        status_code = code

    try:
        raise _LitellmError(msg)
    except _LitellmError as orig:
        try:
            raise LLMError(f"LLM HTTP {code}: {msg}") from orig
        except LLMError as e:
            return e


def test_retryable_uses_structural_status_code():
    """状态码优先于文案：异常链里有 status_code 时不再靠字符串猜。"""
    assert _is_retryable_llm_error(_raised_with_status(429))
    assert _is_retryable_llm_error(_raised_with_status(503))
    # 4xx 鉴权/参数类不可重试——即使文案里恰好出现 "HTTP 429" 也不会误判为可重试
    assert not _is_retryable_llm_error(_raised_with_status(401, "see HTTP 429 docs"))
    assert not _is_retryable_llm_error(_raised_with_status(400))


def test_retryable_falls_back_to_exception_type():
    """无状态码时按 litellm 异常类型判定（网络断连 / 限流 / 超时）。"""
    class APIConnectionError(Exception):
        pass

    class BadRequestError(Exception):
        pass

    def _wrap(exc: Exception) -> LLMError:
        try:
            raise exc
        except Exception as orig:
            try:
                raise LLMError("llm failed") from orig
            except LLMError as e:
                return e

    assert _is_retryable_llm_error(_wrap(APIConnectionError("peer closed")))
    assert not _is_retryable_llm_error(_wrap(BadRequestError("bad")))


def test_retry_after_honored_beyond_backoff_cap():
    """Retry-After 是服务端明确指令，不能被指数退避的 8s 封顶压掉。

    provider 要求等 30s 时若 8s 就重试，只会再撞一次 429。封顶仅防荒谬值（如 3600）。
    """
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr("synapse_agent.llm.asyncio.sleep", fake_sleep)
        r = LLMRouter()
        a = FakeAdapter(failures=["LLM HTTP 429 (Retry-After: 30): slow down"])
        r.register("fake", a)
        asyncio.run(r.chat([], model="fake"))
    finally:
        monkeypatch.undo()
    assert sleeps == [30.0], f"Retry-After=30 被错误封顶为 {sleeps}"


def test_retry_after_capped_at_sane_maximum():
    """封顶仍需存在：服务端给出荒谬值（3600s）时不能真睡一小时。"""
    from synapse_agent.llm import _MAX_RETRY_AFTER_DELAY

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr("synapse_agent.llm.asyncio.sleep", fake_sleep)
        r = LLMRouter()
        a = FakeAdapter(failures=["LLM HTTP 429 (Retry-After: 3600): absurd"])
        r.register("fake", a)
        asyncio.run(r.chat([], model="fake"))
    finally:
        monkeypatch.undo()
    assert sleeps == [_MAX_RETRY_AFTER_DELAY]


def test_dump_400_requires_explicit_opt_in(tmp_path, monkeypatch):
    """400 诊断落盘默认关闭——含会话数据，且无开关时多实例会互相覆盖。"""
    from synapse_agent.llm import _dump_400

    monkeypatch.chdir(tmp_path)
    payload = {
        "model": "m", "temperature": 0.2, "max_tokens": 10, "tools": [],
        "messages": [{"role": "user", "content": "会话正文"},
                     {"role": "assistant", "content": "回复"}],
    }
    # 默认不开 → 不落盘
    monkeypatch.delenv("SA_DEBUG_400", raising=False)
    _dump_400(payload, "LLM HTTP 400: bad")
    assert not (tmp_path / ".sa_400_debug.json").exists(), "默认不应写诊断文件"

    # 显式开启 → 落盘
    monkeypatch.setenv("SA_DEBUG_400", "1")
    _dump_400(payload, "LLM HTTP 400: bad")
    f = tmp_path / ".sa_400_debug.json"
    assert f.exists()
    written = f.read_text(encoding="utf-8")
    assert "会话正文" in written or "user" in written
