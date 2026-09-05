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
        "北京 26 度",
    ], on_messages)
    out = run(agent.run("t1", "北京天气"))
    assert "26 度" in out["reply"]
    assert seen["tool_content"]
    wrapped = seen["tool_content"][0]
    assert wrapped.startswith("<untrusted_data>")
    assert wrapped.endswith("</untrusted_data>")
    assert "北京" in wrapped or "temp_c" in wrapped


def test_anomaly_duplicate_args_injects_redirect(tmp_path):
    """完全相同参数连续调用 ≥3 次 → 引擎硬锁拒绝后续执行。

    通道说明（2026-09-06）：软提示注入（anomaly_warning）09-03 已移除；ASI10
    硬锁检测点已从 _exec_one（影子执行容器，tool_calls_log 每轮仅本条）修复移到
    tool_node 主 state 合并后统一执行（_run_anomaly_locks）——同参锁/语义锁现在
    基于完整跨轮累计历史判定。_dup_sig 改道提示（llm_node 注入）仍在，二者协同：
    第 3 次同参后置锁，第 4 次起调用被引擎拒绝（秒返不空转）。
    """
    seen = {"rejected": False}

    def on_messages(msgs):
        for m in msgs:
            if m.get("role") == "tool" and "已被引擎锁定" in m.get("content", ""):
                seen["rejected"] = True

    # 预检消耗 1 个 tc：6 个 tc 实际执行 5 次，第 3 次后置锁 → 第 4/5 次被拒
    script = [tc("get_weather", {"city": "北京"}, cid=f"c{i}") for i in range(6)] + ["最终回答：换个方式。"]
    agent = make_agent(tmp_path, script, on_messages)
    agent._tool_cache_ttl = 0  # 隔离 TTL 缓存层，直测调用级硬锁
    out = run(agent.run("t2", "查北京天气，多试几次"))
    assert out.get("reply")
    assert seen.get("rejected"), "同参重复 ≥3 后引擎应拒绝执行（硬锁，第 4 次起）"
    state = agent.sessions["t2"]
    assert state.scratchpad.get("_stop_lock") == "get_weather", "止损锁应指向该工具"


def test_anomaly_lock_released_after_switch(tmp_path):
    """硬锁后换路（调用其它工具成功）→ 止损锁解除，不持续锁死会话。"""
    agent = make_agent(tmp_path, [
        tc("get_weather", {"city": "北京"}), "北京 26 度",
        tc("get_weather", {"city": "北京"}), "北京 26 度",
        tc("get_weather", {"city": "北京"}), "北京 26 度",   # 第 3 次同参 → 置锁
        tc("get_time", {}), "现在是 10:00",                   # 换路成功 → 解锁
        "好的，先这样",                                       # 模型收尾
    ])

    @agent.registry.tool
    def get_time() -> dict:
        """获取当前时间。"""
        return {"now": "10:00"}

    agent._tool_cache_ttl = 0  # 隔离 TTL 缓存层，直测换路解锁
    out = run(agent.run("t3", "查北京天气"))
    assert out.get("reply")
    state = agent.sessions["t3"]
    assert state.scratchpad.get("_stop_lock") is None, "换路成功后止损锁应已解除"


def test_normal_sequence_no_lock(tmp_path):
    """正常交替调用（不同参数）不触发硬锁。"""
    agent = make_agent(tmp_path, [
        tc("get_weather", {"city": "北京"}), "北京 26 度",
        tc("get_weather", {"city": "上海"}), "上海 25 度",
        tc("get_weather", {"city": "广州"}), "广州 30 度",
        "三城天气如上",
    ])
    out = run(agent.run("t4", "查三城天气"))
    assert out.get("reply")
    state = agent.sessions["t4"]
    assert state.scratchpad.get("_stop_lock") is None, "交替调用不应触发硬锁"
