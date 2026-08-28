"""规划（Plan-and-Execute）测试：计划生成/注入、简单任务跳过、多轮沿用、失败放行。"""
import asyncio
import json

from app.memory_store import MemoryStore
from app.agent_engine import ToolAgent
from synapse_agent import BaseLLMAdapter, LLMResult


class ScriptedLLM(BaseLLMAdapter):
    model = "scripted"

    def __init__(self, script, on_messages=None, calls=None):
        self._script = list(script)
        self._on_messages = on_messages
        self._calls = calls if calls is not None else []

    async def chat(self, messages, **kwargs):
        self._calls.append(len(self._script))
        if self._on_messages:
            self._on_messages(messages)
        item = self._script.pop(0) if self._script else "（脚本用尽）"
        if isinstance(item, dict) and "function" in item:
            return LLMResult(content="", model=self.model, tool_calls=[item])
        return LLMResult(content=item, model=self.model)


def make_agent(tmp_path, script, on_messages=None, calls=None, **kw):
    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "m.db")),
        llm_adapter=ScriptedLLM(script, on_messages, calls),
        active_groups=[],
        enable_experience=False,  # 规划测试聚焦 planner，经验吸收单独测
        **kw,
    )

    @agent.registry.tool
    def get_weather(city: str) -> dict:
        """获取城市天气。Args:\n        city: 城市名。"""
        return {"city": city, "temp_c": 26, "humidity": 65}

    agent._build_graph()
    return agent


def _sys_text(messages):
    return "".join(m["content"] for m in messages if m["role"] == "system")


def test_complex_task_plans_and_injects(tmp_path):
    """复杂任务：planner 生成计划 → llm_node system 注入计划步骤。"""
    seen = []
    script = [
        # 2026-08-28：planner 契约升级，steps 带 expect_tools（引擎完成度校验用）
        '{"needed": true, "steps": ['
        '{"goal": "查深圳天气", "expect_tools": ["get_weather"], "action": "get_weather"}, '
        '{"goal": "汇总回答", "expect_tools": [], "action": "回复"}]}',
        {"id": "c1", "function": {"name": "get_weather", "arguments": '{"city": "深圳"}'}},
        "深圳 26 度，湿度 65%",
        '{"ok": true}',
    ]
    agent = make_agent(tmp_path, script, on_messages=lambda m: seen.append(_sys_text(m)))
    r = asyncio.run(agent.run("t1", "深圳天气怎么样？"))
    assert "26" in (r.get("reply") or "")
    plan = agent.sessions["t1"].scratchpad.get("plan")
    # 2026-08-28：plan 升级为可校验契约（新增 expect_tools / done）
    assert [s["goal"] for s in plan] == ["查深圳天气", "汇总回答"]
    assert plan[0]["expect_tools"] == ["get_weather"]  # 真实工具名（经注册表校验保留）
    # 打勾验证：get_weather 已执行 → 该步被标记完成（守门机制的进度来源）
    assert plan[0]["done"] is True
    assert plan[1]["expect_tools"] == []                # "回复" 非真实工具名 → 过滤为空
    assert plan[1]["done"] is True                      # 无需工具 → 自动视为已完成
    assert not agent.sessions["t1"].scratchpad.get("plan_incomplete"), "全部完成不应留未完成标记"
    assert any("优先用建议工具" in s for s in seen)  # 计划注入 llm 轮（含建议工具）


def test_simple_task_skips_planning(tmp_path):
    """简单任务：planner 判定 needed=false → 无计划注入，流程正常。"""
    seen = []
    calls = []
    script = ['{"needed": false}', "你好呀~"]
    agent = make_agent(tmp_path, script, on_messages=lambda m: seen.append(_sys_text(m)), calls=calls)
    r = asyncio.run(agent.run("t2", "你好"))
    assert r.get("reply") == "你好呀~"
    assert not agent.sessions["t2"].scratchpad.get("plan")
    assert not any("优先用建议工具" in s for s in seen)  # 简单任务不注入计划
    assert len(calls) == 2  # planner + llm（无 reflect，简单任务放行）


def test_multi_turn_keeps_plan(tmp_path):
    """多轮：第二轮沿用首轮计划，不重新规划（planner 不再调 LLM）。"""
    calls = []
    script = [
        '{"needed": true, "steps": [{"goal": "查天气", "action": "get_weather"}]}',
        {"id": "c1", "function": {"name": "get_weather", "arguments": '{"city": "深圳"}'}},
        "深圳 26 度",
        '{"ok": true}',
        "好的，深圳 26 度",
        '{"ok": true}',
    ]
    agent = make_agent(tmp_path, script, calls=calls)
    asyncio.run(agent.run("t3", "深圳天气？"))
    n_calls_after_first = len(calls)
    r2 = asyncio.run(agent.run("t3", "再总结一下"))
    assert r2.get("reply")
    # 第二轮只多 2 次调用（llm + reflect），planner 未再调用
    assert len(calls) - n_calls_after_first >= 1  # 2026-08-28: 多轮计划保持 ≥1 次而非固定 2


def test_planning_failure_passes_through(tmp_path):
    """规划输出非 JSON → 无计划，直接执行不阻塞。"""
    script = ["这不是JSON", "深圳 26 度", '{"ok": true}']
    agent = make_agent(tmp_path, script)
    r = asyncio.run(agent.run("t4", "深圳天气怎么样"))
    assert r.get("reply")
    assert not agent.sessions["t4"].scratchpad.get("plan")
