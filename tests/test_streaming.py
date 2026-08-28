"""流式输出测试：DeepSeek SSE 逐帧解析 + stream_chat 降级回调。"""
import asyncio
import json
import unittest.mock as mock

import pytest

from synapse_agent import BaseLLMAdapter, DeepSeekAdapter, LLMResult


def _frame(delta=None, usage=None, done=False):
    if done:
        return b"data: [DONE]\n"
    d: dict = {}
    if delta is not None:
        d["choices"] = [{"delta": delta}]
    if usage:
        d["usage"] = usage
    return ("data: " + json.dumps(d, ensure_ascii=False) + "\n").encode("utf-8")


class _SSEResponse:
    """模拟 urllib 流式响应（可迭代字节行）。"""

    def __init__(self, frames):
        self._frames = list(frames) + [_frame(done=True)]
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return iter(self._frames)


@pytest.fixture
def adapter() -> DeepSeekAdapter:
    return DeepSeekAdapter(api_key="test", model="m", base_url="https://example.com/v1")


def _patch_urlopen(frames):
    return mock.patch("urllib.request.urlopen", return_value=_SSEResponse(frames))


def test_stream_content_chunks(adapter):
    """content 增量逐帧回调，返回聚合完整内容。"""
    frames = [
        _frame({"content": "你好"}),
        _frame({"content": "世界"}),
        _frame(None, usage={"total_tokens": 10}),
    ]
    got: list = []

    with _patch_urlopen(frames):
        result = asyncio.run(adapter.stream_chat([{"role": "user", "content": "hi"}], on_token=got.append))

    assert got == ["你好", "世界"]
    assert result.content == "你好世界"
    assert result.usage["total_tokens"] == 10


def test_stream_tool_calls_aggregated_not_streamed(adapter):
    """tool_calls 增量只聚合不回调（工具调用轮不流式上抛）。"""
    frames = [
        _frame({"tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": {"name": "get_weather", "arguments": ""}}]}),
        _frame({"tool_calls": [{"index": 0, "function": {"arguments": '{"city":'}}]}),
        _frame({"tool_calls": [{"index": 0, "function": {"arguments": '"深圳"}'}}]}),
    ]
    got: list = []

    with _patch_urlopen(frames):
        result = asyncio.run(adapter.stream_chat([{"role": "user", "content": "天气"}], on_token=got.append))

    assert got == []  # 工具调用不流式
    assert result.content == ""
    assert len(result.tool_calls) == 1
    tc = result.tool_calls[0]
    assert tc["id"] == "call_1"
    assert tc["function"]["name"] == "get_weather"
    assert json.loads(tc["function"]["arguments"]) == {"city": "深圳"}


def test_stream_reasoning_not_in_content(adapter):
    """reasoning_content 单独聚合，不进 content、不回调。"""
    frames = [
        _frame({"reasoning_content": "思考中"}),
        _frame({"content": "答案"}),
    ]
    got: list = []

    with _patch_urlopen(frames):
        result = asyncio.run(adapter.stream_chat([{"role": "user", "content": "q"}], on_token=got.append))

    assert got == ["答案"]
    assert result.content == "答案"
    assert result.reasoning == "思考中"


def test_stream_http_error_raises(adapter):
    """HTTP 错误 → LLMError。"""
    import io
    import urllib.error

    err = urllib.error.HTTPError("https://x/chat/completions", 500, "Internal", {}, io.BytesIO(b"boom"))
    with mock.patch("urllib.request.urlopen", side_effect=err), \
            pytest.raises(Exception, match="HTTP 500"):
        asyncio.run(adapter.stream_chat([{"role": "user", "content": "x"}]))


class _Fallback(BaseLLMAdapter):
    """无真流式实现的适配器：验证基类降级（一次性回调完整内容）。"""

    model = "fallback"

    async def chat(self, messages, **kwargs):
        return LLMResult(content="完整回答", model=self.model)


def test_stream_chat_fallback_once():
    got: list = []
    result = asyncio.run(_Fallback().stream_chat([{"role": "user", "content": "hi"}], on_token=got.append))
    assert got == ["完整回答"]
    assert result.content == "完整回答"
