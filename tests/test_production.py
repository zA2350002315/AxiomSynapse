"""生产级分层框架新增功能的测试：

ToolRegistry（JSON Schema 提取 / safe_call 校验）/ CoTProcessor / JSONFixerNode /
Checkpoint Savers / LLMRouter 多模型路由。
"""
import asyncio
import json

import pytest

from synapse_agent import (
    BaseLLMAdapter,
    BaseCheckpointSaver,
    CoTProcessor,
    DeepSeekAdapter,
    JSONFixerNode,
    LLMResult,
    LLMRouter,
    MemoryCheckpointSaver,
    SQLiteCheckpointSaver,
    SynapseState,
    ToolRegistry,
)


def run(coro):
    return asyncio.run(coro)


# ============================================================================
# ToolRegistry
# ============================================================================


def test_tool_registry_extracts_json_schema():
    registry = ToolRegistry()

    @registry.tool
    def get_weather(city: str, unit: str = "celsius") -> dict:
        """获取指定城市的天气。

        Args:
            city: 城市名称。
            unit: 温度单位。
        """
        return {"city": city, "temp_c": 26}

    spec = registry.get("get_weather")
    assert spec.description == "获取指定城市的天气。"
    assert spec.parameters["type"] == "object"
    assert spec.parameters["required"] == ["city"]
    assert spec.parameters["properties"]["city"]["type"] == "string"
    assert spec.parameters["properties"]["city"]["description"] == "城市名称。"
    assert spec.parameters["properties"]["unit"]["type"] == "string"
    assert spec.parameters["properties"]["unit"]["default"] == "celsius"

    # OpenAI function-calling 导出格式
    fn = registry.to_openapi_functions()[0]
    assert fn["type"] == "function"
    assert fn["function"]["name"] == "get_weather"


def test_tool_safe_call_validation_and_capture():
    registry = ToolRegistry()

    @registry.tool
    def add(a: int, b: int = 0) -> int:
        """加法。Args:\n        a: 加数。\n        b: 加数。"""
        return a + b

    # 成功
    ok = run(registry.acall("add", a=1, b=2))
    assert ok.ok and ok.result == 3

    # 参数类型错误 -> ValidationError 被捕获为标准化 error
    bad = run(registry.acall("add", a="not-an-int"))
    assert not bad.ok
    assert "参数校验失败" in bad.error
    assert "字段[a]" in bad.error

    # 未知工具
    unknown = run(registry.acall("nope"))
    assert not unknown.ok and "Unknown tool" in unknown.error


def test_tool_parse_tool_call():
    registry = ToolRegistry()

    @registry.tool
    def get_weather(city: str) -> dict:
        """天气。Args:\n        city: 城市。"""
        return {}

    # 合法调用
    call = registry.parse_tool_call('{"action": "get_weather", "args": {"city": "深圳"}}')
    assert call.ok and call.name == "get_weather" and call.args == {"city": "深圳"}

    # 无 JSON -> 视为最终回答
    no_call = registry.parse_tool_call("今天天气很好。")
    assert no_call.ok and no_call.name is None

    # 非法 JSON
    bad_json = registry.parse_tool_call('{"action": "get_weather", "args": {"city": "深圳"')
    assert not bad_json.ok and "JSONDecodeError" in bad_json.error

    # 未知工具
    unknown = registry.parse_tool_call('{"action": "fly", "args": {}}')
    assert not unknown.ok and "未知工具" in unknown.error


def test_parse_tool_call_extracts_from_mixed_text():
    """LLM 输出混杂自然语言与 JSON 时，raw_decode 逐位置扫描仍能提取。"""
    registry = ToolRegistry()

    @registry.tool
    def list_directory(path: str) -> dict:
        """列目录。Args:\n        path: 路径。"""
        return {}

    mixed = '好的喵~ 我来看看（内容里有 {花括号} 也正常）{"action": "list_directory", "args": {"path": "D:/"}}'
    call = registry.parse_tool_call(mixed)
    assert call.ok, call.error
    assert call.name == "list_directory"
    assert call.args == {"path": "D:/"}

    # 纯文本回答（无 JSON）→ 视为最终回答
    plain = registry.parse_tool_call("D 盘根目录有这些文件夹：$RECYCLE.BIN、AAA colorful…")
    assert plain.ok and plain.name is None

    # 最终回答里带花括号（非工具调用形式）→ 仍视为最终回答，不误判为坏 JSON
    curly = registry.parse_tool_call("好的喵~ 一共整理了 {5} 个文件夹，需要我继续吗？")
    assert curly.ok and curly.name is None

    # 明确以 {"action" 开头但格式坏 → 判为工具调用错误（交给 fixer）
    broken = registry.parse_tool_call('{"action": "list_directory", "args": {"path":')
    assert not broken.ok and "JSONDecodeError" in broken.error


# ============================================================================
# CoTProcessor
# ============================================================================


def test_cot_extract_isolates_thoughts():
    cot = CoTProcessor()
    text = "<thought>先推理</thought>\n回答内容"
    cleaned, thoughts = cot.extract(text)
    assert thoughts == ["先推理"]
    assert "先推理" not in cleaned
    assert cleaned == "回答内容"


def test_cot_processor_node_writes_thinking_logs():
    cot = CoTProcessor()
    state = SynapseState(
        thread_id="cot-1",
        messages=[{"role": "assistant", "content": "<thought>内部思考</thought>对外回复"}],
    )
    run(cot(state))
    assert state.scratchpad["thinking_logs"] == ["内部思考"]
    assert state.messages[-1]["content"] == "对外回复"  # 主上下文保持干净


# ============================================================================
# JSONFixerNode
# ============================================================================


def test_fixer_builds_prompt_and_triggers_retry():
    fixer = JSONFixerNode(max_fixes=2)
    state = SynapseState(
        thread_id="fix-1",
        messages=[{"role": "user", "content": "深圳天气？"}],
        scratchpad={"parse_error": "JSONDecodeError: Expecting property name"},
    )
    run(fixer(state))
    assert state.scratchpad["fix_attempts"] == 1
    assert "JSONDecodeError" in state.messages[-1]["content"]
    assert "parse_error" not in state.scratchpad  # 标记已清除 -> 可路由回 LLM


def test_fixer_exhausts_after_max_fixes():
    fixer = JSONFixerNode(max_fixes=1)
    state = SynapseState(
        thread_id="fix-2",
        scratchpad={"tool_error": "参数校验失败: 字段[city]"},
    )
    run(fixer(state))
    run(fixer(state))
    run(fixer(state))  # 第 2 次起超过 max_fixes=1
    assert state.error is not None
    assert "修复超过 1 次" in state.error


# ============================================================================
# Checkpoint Savers
# ============================================================================


@pytest.mark.parametrize("saver", [MemoryCheckpointSaver(), SQLiteCheckpointSaver(":memory:")])
def test_checkpoint_saver_roundtrip(saver: BaseCheckpointSaver):
    state = SynapseState(thread_id="ck-1", messages=[{"role": "user", "content": "hi"}])
    state.scratchpad["k"] = [1, 2, 3]

    run(saver.save("ck-1", state))
    assert run(saver.list_threads()) == ["ck-1"]

    # 修改原 state 不影响快照（深拷贝隔离）
    state.scratchpad["k"].append(4)
    restored = run(saver.load("ck-1"))
    assert restored is not None
    assert restored.scratchpad["k"] == [1, 2, 3]
    assert restored.messages == [{"role": "user", "content": "hi"}]

    assert run(saver.load("missing")) is None
    run(saver.delete("ck-1"))
    assert run(saver.list_threads()) == []


# ============================================================================
# LLMRouter / BaseLLMAdapter
# ============================================================================


class EchoLLM(BaseLLMAdapter):
    model = "echo"

    async def chat(self, messages, **kwargs):
        return LLMResult(content=f"echo:{messages[-1]['content']}", model=self.model)


def test_llm_router_routes_by_model():
    router = LLMRouter()
    router.register("echo", EchoLLM())
    assert router.available_models() == ["echo"]

    result = run(router.chat([{"role": "user", "content": "ping"}], model="echo"))
    assert result.content == "echo:ping"

    # 默认模型 + 未注册模型报错
    result2 = run(router.chat([{"role": "user", "content": "x"}]))
    assert result2.content == "echo:x"
    with pytest.raises(Exception):
        run(router.chat([{"role": "user", "content": "x"}], model="nope"))


def test_deepseek_adapter_constructed_with_env_style_config():
    """DeepSeekAdapter 规范接入方式（不发起网络请求）。"""
    adapter = DeepSeekAdapter(
        api_key="sk-test",
        model="deepseek-v4-flash",
        base_url="https://api.deepseek.com/v1",
    )
    assert adapter.model == "deepseek-v4-flash"
    normalized = adapter.normalize_input([{"role": "user", "content": {"a": 1}}])
    assert normalized == [{"role": "user", "content": '{"a": 1}'}]  # dict content 被 JSON 序列化

    # 解析 OpenAI 兼容响应
    result = adapter.parse_output(
        {"choices": [{"message": {"content": "你好"}}], "model": "deepseek-v4-flash", "usage": {"x": 1}}
    )
    assert result.content == "你好"
    assert result.model == "deepseek-v4-flash"
    # usage 经 _normalize_usage enrich（缓存字段/命中率），断言子集
    assert result.usage["x"] == 1

    # 异常响应 -> LLMError
    with pytest.raises(Exception):
        adapter.parse_output({"choices": []})


def test_normalize_input_filters_malformed():
    """2026-08-28 起清洗语义升级：孤儿 tool 消息丢弃、畸形 tool_calls 剔除、
    空 arguments 补 "{}"（GMICloud 等严格 provider 的 400 根治）。"""
    # 显式指定模型（适配器已无硬编码默认）：本例走推理模型分支，验证 reasoning 占位补齐
    adapter = DeepSeekAdapter(api_key="x", model="deepseek-v4-flash")
    msgs = adapter.normalize_input([
        {"role": "user", "content": None},                        # content None → ""
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "f", "arguments": ""}},
        ]},
        {"role": "tool", "content": {"ok": True}, "tool_call_id": "c1", "extra": "drop-me"},
        {"role": "tool", "content": "orphan"},                    # 无配对 → 孤儿，丢弃
    ])
    assert len(msgs) == 3
    assert msgs[0] == {"role": "user", "content": ""}
    ast = msgs[1]
    assert ast["tool_calls"][0]["function"]["arguments"] == "{}"  # 空 arguments 补 {}
    assert ast.get("reasoning_content")                           # 推理模型工具轮补占位
    assert msgs[2] == {"role": "tool", "content": '{"ok": true}', "tool_call_id": "c1"}
    assert "extra" not in msgs[2]
    assert all(m.get("tool_call_id") != "orphan" for m in msgs)   # 孤儿已丢弃
