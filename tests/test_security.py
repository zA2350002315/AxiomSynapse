"""安全增强单测：输入通道分离（untrusted_data 包裹）+ 异常序列检测。"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.memory_store import MemoryStore
from app.agent_engine import ToolAgent

from tests.test_agent_engine import ScriptedLLM, tc  # noqa: E402


class _Scripted(ScriptedLLM):
    """带消息观测的脚本 LLM（测试断言用）。"""

    def __init__(self, script, on_messages=None):
        super().__init__(script)
        self._on_messages = on_messages

    async def chat(self, messages, **kwargs):
        if self._on_messages:
            self._on_messages(messages)
        return await super().chat(messages, **kwargs)


def make_agent(tmp_path, script, on_messages=None, **kw):
    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "m.db")),
        llm_adapter=_Scripted(script, on_messages),
        active_groups=[],
        enable_planning=False,
        enable_experience=False,
        **kw,
    )

    @agent.registry.tool
    def get_weather(city: str) -> dict:
        """获取城市天气。Args:\n        city: 城市名。"""
        return {"city": city, "temp_c": 26, "condition": "多云"}

    agent._build_graph()
    return agent


def run(coro):
    return asyncio.run(coro)


def test_tool_result_wrapped_untrusted(tmp_path):
    """工具成功结果被 <untrusted_data> 包裹（输入通道分离）。"""
    seen = {"tool_content": []}

    def on_messages(msgs):
        # accumulate：reflect 评估调用无 tool 消息，不能覆盖已观测值
        for m in msgs:
            if m.get("role") == "tool":
                seen["tool_content"].append(m["content"])

    agent = make_agent(tmp_path, [
        tc("get_weather", {"city": "北京"}),
        "北京 20 度",
    ], on_messages)
    out = run(agent.run("t1", "北京天气"))
    assert "20 度" in out["reply"]
    assert seen["tool_content"]
    wrapped = seen["tool_content"][0]
    assert wrapped.startswith("<untrusted_data>")
    assert wrapped.endswith("</untrusted_data>")
    assert "北京" in wrapped or "temp_c" in wrapped


def test_anomaly_continuous_injects_warning(tmp_path):
    """连续 4 次同一工具调用 → 注入换路警告。"""
    seen = {"warned": False}

    def on_messages(msgs):
        for m in msgs:
            if m.get("role") == "system" and "检测到连续" in m.get("content", ""):
                seen["warned"] = True

    # 连续 4 次工具调用（每次 llm 都发起新调用，不总结），第 4 次触发检测
    script = [tc("get_weather", {"city": "北京"}, cid=f"c{i}") for i in range(4)] + ["最终回答：换个方式。"]
    agent = make_agent(tmp_path, script, on_messages)
    out = run(agent.run("t2", "查北京天气，多试几次"))
    assert out.get("reply")
    assert seen.get("warned"), "连续调用应触发 anomaly_warning 注入"


def test_anomaly_resets_after_warning(tmp_path):
    """警告注入后清除（不再持续占用上下文）。"""
    agent = make_agent(tmp_path, [
        tc("get_weather", {"city": "北京"}), "北京 20 度",
        tc("get_weather", {"city": "北京"}), "北京 20 度",
        tc("get_weather", {"city": "北京"}), "北京 20 度",
        tc("get_weather", {"city": "北京"}), "北京 20 度",
        "好的，北京 20 度",  # 警告后模型收敛
    ])
    out = run(agent.run("t3", "查北京天气"))
    state = agent.sessions["t3"]
    assert "anomaly_warning" not in state.scratchpad, "警告应已被消费清除"


def test_normal_sequence_no_warning(tmp_path):
    """正常交替调用不触发警告。"""
    seen = {}

    def on_messages(msgs):
        for m in msgs:
            if m.get("role") == "system" and "检测到连续" in m.get("content", ""):
                seen["warned"] = True

    agent = make_agent(tmp_path, [
        tc("get_weather", {"city": "北京"}), "北京 20 度",
        tc("get_weather", {"city": "上海"}), "上海 25 度",
        tc("get_weather", {"city": "广州"}), "广州 30 度",
        "三城天气如上",
    ], on_messages)
    run(agent.run("t4", "查三城天气"))
    assert not seen.get("warned"), "交替调用不应误报"
