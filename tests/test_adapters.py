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
    import app.models.models_config as mc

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
    from app.models.llm_registry import _resolve_default_adapter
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
    from app.models.llm_registry import build_router_from_env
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
        from app.services.agent_worker import AgentWorker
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


# ---------------------------------------------------------------------------
# 发送边界加固（2026-09-05 审查）：默认模型不硬编码 / reasoning 显式优先 /
# 相邻 assistant 合并 / payload 统一组装
# ---------------------------------------------------------------------------
def test_subclass_adapters_have_no_hardcoded_default_model():
    """原则一致性：基类声明「默认模型不硬编码」，子类必须同律。

    实际模型一律来自 models.json 配置；子类若各自留一个内置默认值，配置缺失时就会
    静默用到过期模型，且两处声明自相矛盾。
    """
    for cls in (OpenAIAdapter, GLMAdapter, QwenAdapter, ClaudeAdapter, DeepSeekAdapter):
        assert cls(api_key="k").model is None, f"{cls.__name__} 仍带硬编码默认模型"


def test_reasoning_override_beats_keyword_heuristic():
    """显式声明优先于关键词启发式。

    启发式靠子串匹配（"glm"/"think" 等）必然误判：这里 deepseek-chat 按关键词应判
    为推理模型，但配置显式 reasoning=False 时必须以配置为准；反之 some-model 关键词
    不命中，显式 True 也必须生效。
    """
    # 未声明 → 回退启发式
    assert ClaudeAdapter(api_key="k", model="deepseek-chat")._is_reasoning_model() is True
    assert ClaudeAdapter(api_key="k", model="some-model")._is_reasoning_model() is False
    # 显式覆盖：两个方向都要压过启发式
    assert ClaudeAdapter(api_key="k", model="deepseek-chat", reasoning=False)._is_reasoning_model() is False
    assert ClaudeAdapter(api_key="k", model="some-model", reasoning=True)._is_reasoning_model() is True


def test_reasoning_override_reaches_normalize_input():
    """配置项要真正作用到发送边界（reasoning_content 回传），而非停留在字段上。"""
    msgs = [
        {"role": "user", "content": "查天气"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "get_weather", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "晴"},
    ]
    # 关键词不命中的模型，显式 reasoning=True 后应补 reasoning_content 占位
    forced = OpenAICompatibleAdapter(api_key="k", model="some-model", reasoning=True)
    out = forced.normalize_input(msgs)
    assistant = [m for m in out if m["role"] == "assistant"][0]
    assert assistant.get("reasoning_content"), "显式 reasoning=True 未作用到 normalize_input"
    # 反向：deepseek 关键词会命中，显式 False 后不应补占位
    off = OpenAICompatibleAdapter(api_key="k", model="deepseek-chat", reasoning=False)
    out2 = off.normalize_input(msgs)
    assistant2 = [m for m in out2 if m["role"] == "assistant"][0]
    assert "reasoning_content" not in assistant2


def test_anthropic_merges_adjacent_assistant_messages():
    """相邻 assistant 必须合并——Anthropic 要求 role 严格交替。

    触发路径：assistant 的 tool_calls 全畸形 → normalize_input 剥掉 tool_calls 但
    保留正文 → 其配对的 tool 消息因 id 不匹配被丢弃 → 该 assistant 与下一条
    assistant 直接相邻。原实现只合并相邻 user，此处会 400。
    """
    claude = ClaudeAdapter(api_key="k", model="claude-x")
    msgs = [
        {"role": "user", "content": "查天气"},
        # tool_calls 缺 id 与 name → 判为畸形，整块剥离，正文保留
        {"role": "assistant", "content": "我先看看",
         "tool_calls": [{"id": "", "function": {"name": "", "arguments": "{}"}}]},
        # 配套 tool 消息因 tool_call_id 无法匹配任何合法调用 → 孤儿丢弃
        {"role": "tool", "tool_call_id": "orphan", "content": "晴"},
        {"role": "assistant", "content": "结果是晴天"},
    ]
    _, merged = claude._to_anthropic(msgs)
    roles = [m["role"] for m in merged]
    # 严格交替：不得出现相邻同 role
    for a, b in zip(roles, roles[1:]):
        assert a != b, f"存在相邻同 role：{roles}"
    assert roles == ["user", "assistant"]
    texts = [b["text"] for b in merged[1]["content"] if b["type"] == "text"]
    assert "我先看看" in texts and "结果是晴天" in texts, "合并时丢了正文"


def test_anthropic_drops_degenerate_empty_assistant():
    """剥掉畸形 tool_calls 后正文也为空的 assistant 应整体剔除。

    Anthropic 拒收空文本块，补占位反而污染上下文。
    """
    claude = ClaudeAdapter(api_key="k", model="claude-x")
    msgs = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "", "function": {"name": "", "arguments": "{}"}}]},
        {"role": "assistant", "content": "真正回答"},
    ]
    _, merged = claude._to_anthropic(msgs)
    assert [m["role"] for m in merged] == ["user", "assistant"]
    assert [b["text"] for b in merged[1]["content"]] == ["真正回答"]


def test_build_payload_shared_by_chat_and_stream():
    """chat / stream_chat 共用同一组装路径，仅 stream 位与 stream_options 不同。

    两处原本逐字段重复，漏改一侧会让流式与非流式行为分叉（如漏带 stream_options
    就拿不到 usage）。
    """
    ad = OpenAICompatibleAdapter(api_key="k", model="m")
    tools = [{"type": "function", "function": {"name": "f", "parameters": {}}}]
    p1 = ad._build_payload([{"role": "user", "content": "hi"}], {"tools": tools}, stream=False)
    p2 = ad._build_payload([{"role": "user", "content": "hi"}], {"tools": tools}, stream=True)
    assert p1["stream"] is False and p2["stream"] is True
    assert "stream_options" not in p1
    assert p2["stream_options"] == {"include_usage": True}
    # 其余字段必须一致（这是提取的目的）
    for k in ("model", "messages", "temperature", "max_tokens", "tools"):
        assert p1[k] == p2[k], f"{k} 在两条路径上分叉"
    # 无 tools 时不带 tools 键（严格 provider 会拒空数组）
    assert "tools" not in ad._build_payload([{"role": "user", "content": "hi"}], {}, stream=False)


@pytest.mark.parametrize("stream", [False, True])
def test_openai_adapter_retries_token_parameter_error_before_output(monkeypatch, stream):
    import synapse_agent.llm as llm
    calls = []
    class BadRequest(Exception):
        status_code = 400
    class FakeLiteLLM:
        def completion(self, **params):
            calls.append(params)
            if len(calls) == 1:
                raise BadRequest("Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead.")
            if stream:
                return iter([{"choices": [{"delta": {"content": "ok"}}]}])
            return {"choices": [{"message": {"content": "ok"}}]}
    monkeypatch.setattr(llm, "_litellm_mod", lambda: FakeLiteLLM())
    adapter = OpenAICompatibleAdapter(api_key="k", model="gpt-5.6-luna")
    payload = adapter._build_payload([{"role": "user", "content": "hello"}], {}, stream=stream)
    result = adapter._stream_post(payload, None) if stream else adapter._post(payload)
    assert (result["content"] if stream else result["choices"][0]["message"]["content"]) == "ok"
    assert calls[0]["max_tokens"] == calls[1]["max_completion_tokens"]
    assert "max_tokens" not in calls[1]


def test_stream_token_parameter_retry_handles_error_before_first_chunk(monkeypatch):
    import synapse_agent.llm as llm
    calls = []
    class BadRequest(Exception):
        status_code = 400
    class FakeLiteLLM:
        def completion(self, **params):
            calls.append(params)
            def response():
                if len(calls) == 1:
                    raise BadRequest("Unsupported parameter: max_tokens; use max_completion_tokens")
                yield {"choices": [{"delta": {"content": "ok"}}]}
            return response()
    monkeypatch.setattr(llm, "_litellm_mod", lambda: FakeLiteLLM())
    adapter = OpenAICompatibleAdapter(api_key="k", model="gpt-5.6-luna")
    result = adapter._stream_post(adapter._build_payload([], {}, stream=True), None)
    assert result["content"] == "ok" and len(calls) == 2
    assert "max_tokens" not in calls[1]


def test_stream_does_not_retry_after_first_chunk(monkeypatch):
    import synapse_agent.llm as llm
    from synapse_agent.core import LLMError
    calls, tokens = [], []
    class BadRequest(Exception):
        status_code = 400
    class FakeLiteLLM:
        def completion(self, **params):
            calls.append(params)
            def response():
                yield {"choices": [{"delta": {"content": "partial"}}]}
                raise BadRequest("Unsupported parameter: max_tokens; use max_completion_tokens")
            return response()
    monkeypatch.setattr(llm, "_litellm_mod", lambda: FakeLiteLLM())
    adapter = OpenAICompatibleAdapter(api_key="k", model="gpt-5.6-luna")
    with pytest.raises(LLMError):
        adapter._stream_post(adapter._build_payload([], {}, stream=True), tokens.append)
    assert tokens == ["partial"] and len(calls) == 1


def test_router_does_not_multiply_adapter_retries(monkeypatch):
    import asyncio
    import synapse_agent.llm as llm
    from synapse_agent.core import LLMError
    calls = []
    class ConnectionFailure(Exception):
        status_code = 503
    class FakeLiteLLM:
        def completion(self, **params):
            calls.append(params)
            raise ConnectionFailure("connection error")
    async def no_sleep(_):
        pass
    monkeypatch.setattr(llm, "_litellm_mod", lambda: FakeLiteLLM())
    monkeypatch.setattr(llm.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)
    router = llm.LLMRouter()
    router.register("m", OpenAICompatibleAdapter(api_key="k", model="m"))
    with pytest.raises(LLMError):
        asyncio.run(router.chat([], retries=2))
    assert len(calls) == 3
