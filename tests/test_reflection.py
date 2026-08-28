"""反思（Reflexion）测试：评估→修订→再评估 循环 + 放行策略 + 轮次上限。"""
import asyncio
import json

import pytest

from app.memory_store import MemoryStore
from app.agent_engine import ToolAgent
from synapse_agent import BaseLLMAdapter, LLMResult


class ScriptedLLM(BaseLLMAdapter):
    model = "scripted"

    def __init__(self, script, calls=None):
        self._script = list(script)
        self._calls = calls if calls is not None else []

    async def chat(self, messages, **kwargs):
        self._calls.append(len(self._script))
        item = self._script.pop(0) if self._script else "（脚本用尽）"
        if isinstance(item, dict) and "function" in item:
            return LLMResult(content="", model=self.model, tool_calls=[item])
        return LLMResult(content=item, model=self.model)


def make_agent(tmp_path, script, calls=None, **kw):
    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "m.db")),
        llm_adapter=ScriptedLLM(script, calls),
        active_groups=[],
        enable_planning=False, enable_experience=False,  # 反思测试聚焦 reflect 循环，跳过规划节点
        **kw,
    )

    @agent.registry.tool
    def get_weather(city: str) -> dict:
        """获取城市天气。Args:\n        city: 城市名。"""
        return {"city": city, "temp_c": 26, "humidity": 65}

    agent._build_graph()
    return agent


def test_simple_task_skips_reflection(tmp_path):
    """无工具简单任务：reflect 直接放行，不触发评估 LLM 调用。"""
    calls = []
    agent = make_agent(tmp_path, ["你好呀~"], calls)
    r = asyncio.run(agent.run("t1", "你好"))
    assert r.get("reply") == "你好呀~"
    assert len(calls) == 1  # 只有 llm_node 一次调用，评估没发生


def test_complex_task_pass_on_first_eval(tmp_path):
    """复杂任务 + 评估一次通过：工具轮 → 回答 → 评估 ok → final。"""
    script = [
        {"id": "c1", "function": {"name": "get_weather", "arguments": '{"city": "深圳"}'}},
        "深圳今天 26 度",
        '{"ok": true}',
    ]
    agent = make_agent(tmp_path, script)
    r = asyncio.run(agent.run("t2", "深圳天气怎么样"))
    assert "26" in (r.get("reply") or "")
    assert r["tools_used"] == ["get_weather"]


def test_reflection_revises_and_re_evaluates(tmp_path):
    """评估发现问题 → 回炉修订 → 修订后再评估通过。"""
    script = [
        {"id": "c1", "function": {"name": "get_weather", "arguments": '{"city": "深圳"}'}},
        "深圳今天 26 度",                                        # 初答（缺湿度）
        '{"ok": false, "issues": ["回答缺少湿度信息"]}',        # 评估：发现问题
        "深圳今天 26 度，湿度 65%",                             # 修订
        '{"ok": true}',                                         # 再评估：通过
    ]
    agent = make_agent(tmp_path, script)
    r = asyncio.run(agent.run("t3", "深圳天气怎么样"))
    assert "湿度" in (r.get("reply") or "")  # 修订后的回答
    assert agent.sessions["t3"].scratchpad.get("reflection_count") == 2


def test_reflection_capped_at_max(tmp_path):
    """多次评估不过 → 修订轮数达上限后强制放行（防死循环）。"""
    script = [
        {"id": "c1", "function": {"name": "get_weather", "arguments": '{"city": "深圳"}'}},
        "答一",                                        # 初答
        '{"ok": false, "issues": ["太短"]}',
        "答二",                                        # 修订1
        '{"ok": false, "issues": ["还是太短"]}',
        "答三",                                        # 修订2
        '{"ok": false, "issues": ["依旧太短"]}',
    ]
    agent = make_agent(tmp_path, script)
    r = asyncio.run(agent.run("t4", "深圳天气"))
    assert r.get("reply")  # 有最终输出（被强制放行）
    assert agent.sessions["t4"].scratchpad.get("reflection_count") == 2  # 2026-08-28 cap 改 2


def test_eval_failure_passes_through(tmp_path):
    """评估输出非法 JSON → 放行不阻塞。"""
    script = [
        {"id": "c1", "function": {"name": "get_weather", "arguments": '{"city": "深圳"}'}},
        "深圳 26 度",
        "不是JSON的乱回答",
    ]
    agent = make_agent(tmp_path, script)
    r = asyncio.run(agent.run("t5", "天气"))
    assert r.get("reply")  # 正常完成
