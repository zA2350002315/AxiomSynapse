"""结构化输出校验 + 依赖注入测试 —— 离线，零 LLM。

覆盖：extract_json 健壮性 / validate_json 漂移异常 / PlannerOutput 校验 /
with_context 注入 / session_info 工具注册与调用 / 规划节点漂移降级。
（ReflectOutput 校验用例已随 Reflexion 下线一并删除——2026-09-04 裁决）
"""
import asyncio
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.structured import (  # noqa: E402
    StructuredOutputError,
    ToolContext,
    extract_json,
    validate_json,
    with_context,
)


# ---------- extract_json ----------
class TestExtractJson:
    def test_plain_object(self):
        assert extract_json('{"needed": true}') == '{"needed": true}'

    def test_fenced_code_block(self):
        text = '回答：\n```json\n{"needed": true}\n```\n完'
        assert '{"needed": true}' in extract_json(text)

    def test_noise_around(self):
        assert extract_json('结果是 {"needed": false} 结束') == '{"needed": false}'

    def test_array_fallback(self):
        assert extract_json('[1,2,3]') == '[1,2,3]'

    def test_empty_raises(self):
        with pytest.raises(StructuredOutputError):
            extract_json("")

    def test_no_json_raises(self):
        with pytest.raises(StructuredOutputError):
            extract_json("纯文本没有 JSON")


# ---------- validate_json ----------
class _Demo(BaseModel):
    name: str
    count: int = 0


class TestValidateJson:
    def test_valid_passes(self):
        d = validate_json('{"name": "x", "count": 3}', _Demo)
        assert d.name == "x" and d.count == 3

    def test_valid_from_noisy_text(self):
        d = validate_json('```json\n{"name": "y"}\n```', _Demo)
        assert d.name == "y"

    def test_schema_drift_raises_with_raw(self):
        with pytest.raises(StructuredOutputError) as ei:
            validate_json('{"count": 5}', _Demo)  # 缺 name
        assert "name" in str(ei.value)
        assert ei.value.raw == '{"count": 5}'

    def test_invalid_json_raises(self):
        with pytest.raises(StructuredOutputError):
            validate_json('{"name": 未闭合', _Demo)

    def test_wrong_type_raises(self):
        with pytest.raises(StructuredOutputError):
            validate_json('{"name": 123}', _Demo)  # name 应为 str


# ---------- 业务 schema（planner/reflect） ----------
class TestBusinessSchemas:
    def test_planner_needed_true(self):
        from app.agent_engine import PlannerOutput
        p = validate_json('{"needed": true, "steps": [{"goal": "查数据", "action": "db_query"}]}', PlannerOutput)
        assert p.needed and p.steps[0]["goal"] == "查数据"

    def test_planner_default_not_needed(self):
        from app.agent_engine import PlannerOutput
        p = validate_json('{}', PlannerOutput)  # 缺字段 → 默认 needed=false
        assert not p.needed
    # test_reflect_output / test_reflect_default_ok 已删除：Reflexion 整体下线
    # （2026-09-04 裁决"评估器误伤诚实回答"），ReflectOutput schema 不复存在。


# ---------- 依赖注入 ----------
class TestDependencyInjection:
    def test_async_context_tool_is_awaited_by_registry(self):
        import inspect
        from synapse_agent import ToolRegistry
        async def tool(ctx: ToolContext, value: int) -> str:
            await asyncio.sleep(0)
            return f"{ctx.thread_id}:{value}"
        wrapped = with_context(tool, ToolContext(thread_id="async-context"))
        assert inspect.iscoroutinefunction(wrapped)
        registry = ToolRegistry()
        registry.register(wrapped)
        result = asyncio.run(registry.acall("tool", value=7))
        assert result.ok and result.result == "async-context:7"

    def test_with_context_injects_ctx(self):
        ctx = ToolContext(thread_id="t-1", model="m")
        calls = {}

        def tool(ctx: ToolContext, query: str) -> str:
            calls["thread"] = ctx.thread_id
            calls["model"] = ctx.model
            return f"q={query}"

        wrapped = with_context(tool, ctx)
        out = wrapped(query="hello")
        assert out == "q=hello"
        assert calls["thread"] == "t-1" and calls["model"] == "m"

    def test_with_context_kwargs_ctx_wins(self):
        ctx = ToolContext(thread_id="t-1")

        def tool(ctx: ToolContext, x: int) -> str:
            return f"{ctx.thread_id}:{x}"

        wrapped = with_context(tool, ctx)
        assert wrapped(x=7) == "t-1:7"

    def test_session_info_registered(self):
        from app.agent_engine import ToolAgent
        from synapse_agent.llm import BaseLLMAdapter, LLMResult

        class _Mock(BaseLLMAdapter):
            async def chat(self, *a, **k):
                return LLMResult(content="ok")

        agent = ToolAgent(model="deepseek-v4-flash", llm_adapter=_Mock(),
                          sensitive_tools=set(), enable_planning=False, echo=False)
        spec = agent.tool_specs()
        assert "session_info" in {s["name"] for s in spec}

    def test_session_info_returns_context(self):
        from app.agent_engine import ToolAgent
        from synapse_agent.llm import BaseLLMAdapter, LLMResult

        class _Mock(BaseLLMAdapter):
            async def chat(self, *a, **k):
                return LLMResult(content="ok")

        agent = ToolAgent(model="deepseek-v4-flash", llm_adapter=_Mock(),
                          sensitive_tools=set(), enable_planning=False, echo=False)
        # 模拟 run() 内：thread/model 经 ContextVar 注入（并发安全）
        agent._thread_id_ctx.set("eval-t")
        agent._run_model_ctx.set("deepseek-v4-flash")
        res = asyncio.run(agent.registry.acall("session_info"))
        assert res.ok and "eval-t" in res.result


# ---------- 漂移降级（planner/reflect 节点在漂移时不炸） ----------
class TestDriftGraceful:
    def test_validate_json_drift_caught_in_planner_logic(self):
        # 漂移 → StructuredOutputError（可被 planner_node 捕获降级，不抛到上层）
        from app.agent_engine import PlannerOutput
        with pytest.raises(StructuredOutputError):
            validate_json("抱歉我直接回答了，没有 JSON。", PlannerOutput)
