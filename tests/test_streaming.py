"""流式输出测试：litellm 边界打桩 + stream_chat 聚合/降级回调。

2026-08-28 随传输内核迁移 litellm 重写打桩点：旧版 mock urllib.request.urlopen，
litellm 内核（httpx）绕过导致假请求漏到真实网络；现统一 mock
``synapse_agent.llm._litellm_mod``（适配器唯一 litellm 入口），chunk 用纯 dict
（_objget 原生兼容 dict/对象两种形态），测试完全离线。
"""
import asyncio
import json
import unittest.mock as mock

import pytest

from synapse_agent import BaseLLMAdapter, DeepSeekAdapter, LLMResult


def _chunk(delta=None, usage=None):
    """构造 litellm 流式 chunk（dict 形态，与 _objget 契约兼容）。"""
    d: dict = {}
    if delta is not None:
        d["choices"] = [{"delta": delta}]
    if usage:
        d["usage"] = usage
    return d


def _patch_litellm(chunks=None, error=None):
    """打桩适配器的 litellm 入口：completion 返回给定 chunk 流或抛给定异常。"""
    fake = mock.MagicMock()
    if error is not None:
        fake.completion = mock.MagicMock(side_effect=error)
    else:
        fake.completion = mock.MagicMock(return_value=iter(chunks or []))
    return mock.patch("synapse_agent.llm._litellm_mod", return_value=fake)


@pytest.fixture
def adapter() -> DeepSeekAdapter:
    return DeepSeekAdapter(api_key="test", model="m", base_url="https://example.com/v1")


def test_stream_content_chunks(adapter):
    """content 增量逐帧回调，返回聚合完整内容。"""
    chunks = [
        _chunk({"content": "你好"}),
        _chunk({"content": "世界"}),
        _chunk(None, usage={"total_tokens": 10}),
    ]
    got: list = []

    with _patch_litellm(chunks):
        result = asyncio.run(adapter.stream_chat([{"role": "user", "content": "hi"}], on_token=got.append))

    assert got == ["你好", "世界"]
    assert result.content == "你好世界"
    assert result.usage["total_tokens"] == 10


def test_stream_tool_calls_aggregated_not_streamed(adapter):
    """tool_calls 增量只聚合不回调（工具调用轮不流式上抛）。"""
    chunks = [
        _chunk({"tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": {"name": "get_weather", "arguments": ""}}]}),
        _chunk({"tool_calls": [{"index": 0, "function": {"arguments": '{"city":'}}]}),
        _chunk({"tool_calls": [{"index": 0, "function": {"arguments": '"深圳"}'}}]}),
    ]
    got: list = []

    with _patch_litellm(chunks):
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
    chunks = [
        _chunk({"reasoning_content": "思考中"}),
        _chunk({"content": "答案"}),
    ]
    got: list = []

    with _patch_litellm(chunks):
        result = asyncio.run(adapter.stream_chat([{"role": "user", "content": "q"}], on_token=got.append))

    assert got == ["答案"]
    assert result.content == "答案"
    assert result.reasoning == "思考中"


def test_stream_http_error_raises(adapter):
    """HTTP 错误（litellm 异常带 status_code）→ 统一转 LLMError。"""
    err = type("FakeHTTPError", (Exception,), {"status_code": 500})("boom")
    with _patch_litellm(error=err),             pytest.raises(Exception, match="HTTP 500"):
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
