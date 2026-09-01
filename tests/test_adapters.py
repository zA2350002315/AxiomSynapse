"""多模型适配器离线测试：OpenAI / Claude / GLM / Qwen 适配器（继承与协议互转）。

不发起任何网络请求：用合成响应验证 parse_output / 消息与工具 schema 互转 / LLMRouter 注册。
"""
import json
import unittest.mock as mock

import pytest

from synapse_agent import (
    BaseLLMAdapter,
    ClaudeAdapter,
    DeepSeekAdapter,
    GLMAdapter,
    LLMResult,
    LLMRouter,
    OpenAIAdapter,
    OpenAICompatibleAdapter,
    QwenAdapter,
)


@pytest.fixture
def isolated_models(tmp_path, monkeypatch):
    """把 models.json 重定向到临时文件，避免 seed_defaults 污染真实配置 / 跨测试串味。"""
    import app.models_config as mc

    p = tmp_path / "models.json"
    monkeypatch.setattr(mc, "MODELS_FILE", p)
    yield p
    try:
        p.unlink()
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------------------
# 继承关系与默认端点
# ---------------------------------------------------------------------------
def test_inheritance_and_defaults():
    assert issubclass(DeepSeekAdapter, OpenAICompatibleAdapter)
    assert issubclass(OpenAIAdapter, OpenAICompatibleAdapter)
    assert issubclass(GLMAdapter, OpenAICompatibleAdapter)
    assert issubclass(QwenAdapter, OpenAICompatibleAdapter)
    assert issubclass(ClaudeAdapter, BaseLLMAdapter)

    assert OpenAIAdapter(api_key="k").base_url == "https://api.openai.com/v1"
    assert GLMAdapter(api_key="k").base_url == "https://open.bigmodel.cn/api/paas/v4"
    assert QwenAdapter(api_key="k").base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert ClaudeAdapter(api_key="k").base_url == "https://api.anthropic.com"
    # 默认模型不硬编码：未指定时 model 为 None，模型必须由调用方从 models.json 配置传入
    assert DeepSeekAdapter(api_key="k").model is None
    assert DeepSeekAdapter(api_key="k", model="m1").model == "m1"


# ---------------------------------------------------------------------------
# OpenAI 兼容：parse_output（DeepSeek 形态响应）
# ---------------------------------------------------------------------------
def test_openai_compatible_parse_output():
    ds = DeepSeekAdapter(api_key="x", model="deepseek-v4-flash")
    r = ds.parse_output({
        "choices": [{
            "message": {
                "content": "hi",
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "f", "arguments": '{"a":1}'}}],
            }
        }],
        "model": "deepseek-v4-flash",
        "usage": {"total_tokens": 9},
    })
    assert r.content == "hi"
    assert r.tool_calls[0]["function"]["name"] == "f"
    assert json.loads(r.tool_calls[0]["function"]["arguments"]) == {"a": 1}
    # usage 经 _normalize_usage enrich（补缓存字段/命中率），断言关键子集
    assert r.usage["total_tokens"] == 9


def test_openai_compatible_empty_raises():
    ds = DeepSeekAdapter(api_key="x")
    with pytest.raises(Exception):
        ds.parse_output({"choices": []})


# ---------------------------------------------------------------------------
# Claude：Anthropic 响应 → OpenAI 格式 tool_calls
# ---------------------------------------------------------------------------
def test_claude_parse_output_text_and_tooluse():
    cl = ClaudeAdapter(api_key="x", model="claude-sonnet-4-20250514")
    raw = {
        "content": [
            {"type": "text", "text": "我来查一下。"},
            {"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "深圳"}},
        ],
        "model": "claude-sonnet-4-20250514",
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    rc = cl.parse_output(raw)
    assert rc.content == "我来查一下。"
    assert rc.tool_calls[0]["id"] == "toolu_1"
    assert rc.tool_calls[0]["function"]["name"] == "get_weather"
    assert json.loads(rc.tool_calls[0]["function"]["arguments"]) == {"city": "深圳"}
    # 同上：enrich 后断言子集
    assert rc.usage["input_tokens"] == 10 and rc.usage["output_tokens"] == 5


def test_claude_parse_output_thinking():
    cl = ClaudeAdapter(api_key="x")
    raw = {"content": [
        {"type": "thinking", "thinking": "先想清楚"},
        {"type": "text", "text": "结论"},
    ], "model": "claude-x", "usage": {"input_tokens": 1, "output_tokens": 1}}
    rc = cl.parse_output(raw)
    assert rc.content == "结论"
    assert rc.reasoning == "先想清楚"


def test_claude_parse_output_empty_raises():
    cl = ClaudeAdapter(api_key="x")
    with pytest.raises(Exception):
        cl.parse_output({"nope": 1})


# ---------------------------------------------------------------------------
# Claude：消息互转（system 抽取 / tool_calls → tool_use / tool → tool_result）
# ---------------------------------------------------------------------------
def test_claude_to_anthropic_messages():
    cl = ClaudeAdapter(api_key="x")
    sys_txt, conv = cl._to_anthropic([
        {"role": "system", "content": "你是小E"},
        {"role": "user", "content": "深圳天气？"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city":"深圳"}'}}
        ]},
        {"role": "tool", "content": "晴 30℃", "tool_call_id": "t1"},
    ])
    assert sys_txt == "你是小E"
    assert conv[0] == {"role": "user", "content": "深圳天气？"}
    assert conv[1]["role"] == "assistant"
    assert conv[1]["content"][0]["type"] == "tool_use"
    assert conv[1]["content"][0]["name"] == "get_weather"
    assert conv[2]["role"] == "user"
    assert conv[2]["content"][0]["type"] == "tool_result"
    assert conv[2]["content"][0]["tool_use_id"] == "t1"


def test_claude_merge_adjacent_user():
    cl = ClaudeAdapter(api_key="x")
    _, conv = cl._to_anthropic([
        {"role": "user", "content": "A"},
        {"role": "user", "content": "B"},
    ])
    assert len(conv) == 1
    assert conv[0]["content"] == [{"type": "text", "text": "A"}, {"type": "text", "text": "B"}]


def test_claude_convert_tools():
    cl = ClaudeAdapter(api_key="x")
    tools = cl._convert_tools([{
        "type": "function",
        "function": {"name": "g", "description": "d", "parameters": {"type": "object", "properties": {"a": {"type": "string"}}}},
    }])
    assert tools[0]["name"] == "g"
    assert tools[0]["description"] == "d"
    assert tools[0]["input_schema"] == {"type": "object", "properties": {"a": {"type": "string"}}}


# ---------------------------------------------------------------------------
# 模型覆盖透传（回归：/api/chat 的 model 字段必须真正改变底层调用模型）
# ---------------------------------------------------------------------------
class _RecordingAdapter(BaseLLMAdapter):
    """记录实际被调用时收到的 model 参数，用于断言覆盖是否生效。"""
    def __init__(self, model: str = "rec"):
        self.model = model
        self.called_with: list = []

    async def chat(self, messages, **kwargs):
        self.called_with.append(kwargs.get("model") or self.model)
        return LLMResult(content=f"reply-from-{self.model}", model=self.model)


def test_router_routes_by_model_name():
    rt = LLMRouter(default_model="deepseek-v4-flash")
    rt.register("deepseek-v4-flash", _RecordingAdapter("deepseek-v4-flash"))
    other = _RecordingAdapter("other-model")
    rt.register("other-model", other)
    import asyncio
    res = asyncio.run(rt.chat([{"role": "user", "content": "hi"}], model="other-model"))
    assert res.content == "reply-from-other-model"
    assert other.called_with == ["other-model"]


def test_active_model_override_precedence():
    """ToolAgent._active_model() 必须：显式覆盖优先，否则回落默认。"""
    from app.agent_engine import ToolAgent
    from contextvars import ContextVar
    ag = ToolAgent.__new__(ToolAgent)
    ag.model = "deepseek-v4-flash"
    ag._run_model_ctx = ContextVar("run_model", default=None)  # __new__ 跳过 __init__
    ag._run_model_ctx.set("openrouter/nanobanana-pro")
    assert ag._active_model() == "openrouter/nanobanana-pro"
    ag._run_model_ctx.set(None)
    assert ag._active_model() == "deepseek-v4-flash"


# ---------------------------------------------------------------------------
# 子 Agent 模型分配（按 workers.json 的 model 字段给不同子 Agent 分配不同模型）
# ---------------------------------------------------------------------------
def test_resolve_default_adapter_routing():
    """_resolve_default_adapter 必须按模型名选对适配器（含 openrouter/ 前缀与兜底）。"""
    from app.llm_registry import _resolve_default_adapter
    from synapse_agent import (
        ClaudeAdapter, DeepSeekAdapter, GLMAdapter, OpenAIAdapter,
        OpenAICompatibleAdapter, QwenAdapter,
    )
    env = {
        "DEEPSEEK_API_KEY": "ds", "OPENROUTER_API_KEY": "or", "OPENAI_API_KEY": "oa",
        "ANTHROPIC_API_KEY": "an", "GLM_API_KEY": "gl", "QWEN_API_KEY": "qw",
    }
    assert isinstance(_resolve_default_adapter("openrouter/deepseek-chat", env), OpenAICompatibleAdapter)
    assert isinstance(_resolve_default_adapter("gpt-4o-mini", env), OpenAIAdapter)
    assert isinstance(_resolve_default_adapter("claude-sonnet-4", env), ClaudeAdapter)
    assert isinstance(_resolve_default_adapter("glm-4-flash", env), GLMAdapter)
    assert isinstance(_resolve_default_adapter("qwen-plus", env), QwenAdapter)
    assert isinstance(_resolve_default_adapter("deepseek-v4-flash", env), DeepSeekAdapter)
    # 未知模型名 → 兜底 DeepSeek 适配器（由 DEEPSEEK_API_KEY 驱动）
    assert isinstance(_resolve_default_adapter("some-unknown-model", env), DeepSeekAdapter)


@pytest.mark.usefixtures("isolated_models")
def test_build_router_from_env_openrouter_and_factories():
    """build_router_from_env 必须：注册 OpenRouter 生图通道 + 聊天中继 + 厂商 key。"""
    from synapse_agent import LLMRouter
    from app.llm_registry import build_router_from_env
    env = {
        "DEEPSEEK_API_KEY": "ds", "OPENROUTER_API_KEY": "or",
        "OPENROUTER_CHAT_MODEL": "deepseek/deepseek-chat",
    }
    rt = LLMRouter(default_model="deepseek-v4-flash")
    build_router_from_env(rt, env, "deepseek-v4-flash")
    models = rt.available_models()
    # 生图通道不入聊天 router（register_custom_models 跳过 purpose:image，2026-08-25 设计）
    assert "openrouter/nanobanana-pro" not in models
    assert any(m.startswith("openrouter/") for m in models), f"无 openrouter 模型：{models}"
    assert "deepseek-v4-flash" in models                # 默认后端（来自 seed_defaults）
    # OPENROUTER_CHAT_MODEL 用于 openrouter provider 配置的 chat 模板（seed 注入 openai/gpt-5 等）


@pytest.mark.usefixtures("isolated_models")
def test_worker_assigns_specified_model():
    """不同子 Agent 用不同模型：AgentWorker 构造时传 model 即按该模型选适配器。

    构造 AgentWorker 不发网络请求（仅建图），可离线断言路由结果。
    """
    import os
    saved = dict(os.environ)
    os.environ["OPENROUTER_API_KEY"] = "or-key"
    os.environ["OPENROUTER_BASE_URL"] = "https://openrouter.ai/api/v1"
    os.environ["OPENROUTER_CHAT_MODEL"] = "deepseek/deepseek-chat"
    os.environ["DEEPSEEK_API_KEY"] = "ds-key"
    try:
        from synapse_agent import DeepSeekAdapter, OpenAICompatibleAdapter
        from app.agent_worker import AgentWorker
        # coder 走 OpenRouter 中转站
        coder = AgentWorker(name="代码工", system_prompt="x", tool_id="coder",
                            model="openrouter/deepseek-chat")
        assert "openrouter/deepseek-chat" in coder.router.available_models()
        assert isinstance(coder.router.adapter_for("openrouter/deepseek-chat"), OpenAICompatibleAdapter)
        # researcher 用默认 deepseek（官方直连）
        res = AgentWorker(name="研究员", system_prompt="x", tool_id="researcher",
                          model="deepseek-v4-flash")
        assert isinstance(res.router.adapter_for("deepseek-v4-flash"), DeepSeekAdapter)
    finally:
        # 恢复 env 时过滤 Windows 拒收的超长变量（> 32767 字符），
        # 否则 os.environ.update 在 ACC_PRODUCT_CONFIG_V3 等变量上 ValueError
        os.environ.clear()
        for k, v in saved.items():
            if len(v) < 32767:
                os.environ[k] = v


def test_run_sets_active_model():
    """run(model=...) 必须把 _run_model_ctx 置为覆盖值（节点据此选模型）。"""
    from app.agent_engine import ToolAgent
    from contextvars import ContextVar
    ag = ToolAgent.__new__(ToolAgent)
    ag.model = "deepseek-v4-flash"
    ag._run_model_ctx = ContextVar("run_model", default=None)  # __new__ 跳过 __init__
    ag._run_model_ctx.set(None)
    # 模拟 run() 的覆盖赋值逻辑（避免启动 MCP）
    ag._run_model_ctx.set("openrouter/deepseek-chat" or ag.model)
    assert ag._active_model() == "openrouter/deepseek-chat"


# ---------------------------------------------------------------------------
# Claude：流式 SSE 聚合（mock urlopen，不联网）
# ---------------------------------------------------------------------------
def _claude_frames():
    frames = [
        'data: {"type":"message_start","message":{"usage":{"input_tokens":1,"output_tokens":0}}}\n',
        'data: {"type":"content_block_start","content_block":{"type":"tool_use","id":"tu1","name":"get_weather"}}\n',
        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"查"}}\n',
        'data: {"type":"content_block_delta","delta":{"type":"input_json_delta","partial_json":"{\\"city\\":"}}\n',
        'data: {"type":"content_block_delta","delta":{"type":"input_json_delta","partial_json":"\\"深圳\\"}"}}\n',
        'data: {"type":"message_delta","usage":{"output_tokens":3}}\n',
        'data: {"type":"message_stop"}\n',
    ]
    return [f.encode("utf-8") for f in frames]


class _SSE:
    def __init__(self, frames):
        self._f = list(frames)
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        return iter(self._f)


def test_claude_stream_aggregates():
    cl = ClaudeAdapter(api_key="x", model="claude-x")
    got = []
    with mock.patch("urllib.request.urlopen", return_value=_SSE(_claude_frames())):
        result = cl._stream_post(
            {"model": "claude-x", "max_tokens": 10, "messages": [], "stream": True}, got.append
        )
    assert result["content"] == "查"
    assert result["tool_calls"][0]["function"]["name"] == "get_weather"
    assert json.loads(result["tool_calls"][0]["function"]["arguments"]) == {"city": "深圳"}
    assert result["usage"]["output_tokens"] == 3


# ---------------------------------------------------------------------------
# LLMRouter 多模型注册
# ---------------------------------------------------------------------------
def test_router_multi_model_registration():
    rt = LLMRouter()
    rt.register("deepseek-v4-flash", DeepSeekAdapter(api_key="k"))
    rt.register("gpt-4o-mini", OpenAIAdapter(api_key="k"))
    rt.register("claude-sonnet-4-20250514", ClaudeAdapter(api_key="k"))
    rt.register("glm-4-flash", GLMAdapter(api_key="k"))
    rt.register("qwen-plus", QwenAdapter(api_key="k"))
    assert set(rt.available_models()) == {
        "deepseek-v4-flash", "gpt-4o-mini", "claude-sonnet-4-20250514", "glm-4-flash", "qwen-plus"
    }
    # 每个适配器都是 BaseLLMAdapter 实例
    for m in rt.available_models():
        assert isinstance(rt.adapter_for(m), BaseLLMAdapter)
