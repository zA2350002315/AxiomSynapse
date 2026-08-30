"""长期记忆（记忆即决策）测试：存储层 + 引擎集成（remember 工具 / 注入 / 反馈）。"""
import asyncio

import pytest

from app.memory_store import MemoryStore
from app.agent_engine import ToolAgent
from synapse_agent import BaseLLMAdapter, LLMResult


class ScriptedLLM(BaseLLMAdapter):
    """脚本化 mock LLM：依次吐出预设回复（dict 含 function = 工具调用轮）。"""

    model = "scripted"

    def __init__(self, script, on_messages=None):
        self._script = list(script)
        self._on_messages = on_messages

    async def chat(self, messages, **kwargs):
        if self._on_messages:
            self._on_messages(messages)
        item = self._script.pop(0) if self._script else "（脚本用尽）"
        if isinstance(item, dict) and "function" in item:
            return LLMResult(content="", model=self.model, tool_calls=[item])
        return LLMResult(content=item, model=self.model)


def make_agent(tmp_path, script, on_messages=None, **kw):
    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "agent_mem.db")),
        llm_adapter=ScriptedLLM(script, on_messages),
        active_groups=[],
        enable_planning=False, enable_experience=False,  # 脚本化测试聚焦记忆逻辑，跳过规划节点
        **kw,
    )
    agent._build_graph()  # 测试不走 start()，手动建图
    return agent


# ---------- 存储层 ----------

def test_add_and_top_by_score(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.add("preference", "用户喜欢简洁回答", importance=4)
    s.add("fact", "端口 8765 是 Web 服务端口", importance=2)
    top = s.top(2)
    assert [m["kind"] for m in top] == ["preference", "fact"]  # score 降序
    assert s.count() == 2


def test_add_dedup_merges(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    a = s.add("fact", "重复内容", 3)
    b = s.add("fact", "重复内容", 3)
    assert a == b
    assert s.count() == 1
    assert s.top(1)[0]["score"] > 3


def test_search_relevance_boost(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.add("fact", "苹果手机支持面容解锁", 3)
    s.add("fact", "深圳今天下雨", 3)
    hits = s.search("苹果", k=2)
    assert hits[0]["content"].startswith("苹果")
    assert hits[0]["relevance"] > 0


def test_feedback_eliminates_low_score(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    mid = s.add("fact", "过时信息", 2)
    assert s.feedback(mid, -2) is None  # score 2-2=0 → 淘汰
    assert s.count() == 0


def test_feedback_strengthens(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    mid = s.add("fact", "常用结论", 3)
    assert s.feedback(mid, 1) == 4.0
    assert s.count() == 1


def test_invalid_kind_falls_back(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.add("bogus", "内容", 3)
    assert s.top(1)[0]["kind"] == "fact"


# ---------- 引擎集成 ----------

def test_remember_tool_registered(tmp_path):
    agent = make_agent(tmp_path, [])
    names = {s.name for s in agent.registry.list_tools()}
    assert "remember" in names  # 内建常驻工具


def test_remember_writes_via_tool_call(tmp_path):
    """脚本驱动 Agent 调用 remember() → 记忆库落一条。"""
    agent = make_agent(tmp_path, [
        {"id": "call_mem1", "function": {"name": "remember", "arguments": '{"kind":"preference","content":"用户喜欢简短回复","importance":4}'}},
        "好的，已记住你的偏好喵~",
    ])
    asyncio.run(agent.run("t1", "我喜欢简短的回答"))
    assert agent._memory.count() == 1
    assert agent._memory.top(1)[0]["content"] == "用户喜欢简短回复"


def test_inject_top_memory_in_system(tmp_path):
    """预置记忆 → 下一轮 llm_node 的 system 消息包含它。"""
    seen = []

    def capture(messages):
        seen.append("".join(m["content"] for m in messages if m["role"] == "system"))

    agent = make_agent(tmp_path, ["你好呀~"], on_messages=capture)
    agent._memory.add("preference", "用户喜欢超简洁回复", 4)
    asyncio.run(agent.run("t2", "hi"))
    assert any("用户喜欢超简洁回复" in s for s in seen)


def test_feedback_after_run(tmp_path):
    """正常完成 → 本次使用的记忆被强化（+0.5）。

    2026-08-29 注入管道化后：记忆需与请求相关（relevance>0）才注入、才参与
    反馈——故查询须与记忆内容有词项重叠（"深圳"命中）。
    """
    agent = make_agent(tmp_path, ["你好呀~"])
    mid = agent._memory.add("fact", "深圳在广东", 3)
    r = asyncio.run(agent.run("t3", "深圳有什么好玩的？"))
    assert r.get("reply")
    assert agent._memory.top(5, min_score=0.1)[0]["score"] > 3  # 被强化


def test_negative_feedback_on_failure(tmp_path):
    """run 异常（无产出）→ 使用的记忆被衰减。"""
    agent = make_agent(tmp_path, [""])  # 空回复 → 无 final_output
    mid = agent._memory.add("fact", "未经验证的信息", 3)
    asyncio.run(agent.run("t4", "验证信息"))
    # 归因教训（lesson）也可能入库，按内容精确找目标记忆
    row = [m for m in agent._memory.top(10, min_score=0.1)
           if m["content"] == "未经验证的信息"]
    assert row and row[0]["score"] < 3  # 被衰减
