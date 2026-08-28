"""轨迹即经验（Trajectory-as-Experience）测试：技能/教训吸收 + 规划器注入。"""
import asyncio

from app.memory_store import MemoryStore
from app.agent_engine import ToolAgent
from synapse_agent import BaseLLMAdapter, LLMResult


class ScriptedLLM(BaseLLMAdapter):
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
    enable_planning = kw.pop("enable_planning", False)  # 默认跳过 planner，可显式开启
    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "m.db")),
        llm_adapter=ScriptedLLM(script, on_messages),
        active_groups=[],
        enable_planning=enable_planning,
        enable_experience=True,  # 本测试聚焦经验吸收，保持开启
        **kw,
    )

    @agent.registry.tool
    def get_weather(city: str) -> dict:
        """获取城市天气。Args:\n        city: 城市名。"""
        return {"city": city, "temp_c": 26, "humidity": 65}

    agent._build_graph()
    return agent


def _absorb(agent, tid):
    """显式等待后台经验吸收完成（测试里 asyncio.run 会关闭循环，create_task 不保证执行）。"""
    state = agent.sessions[tid]
    return asyncio.run(agent._absorb_experience(state))


def test_success_absorbs_skill(tmp_path):
    """成功高效任务 → skill 记忆写入。"""
    script = [
        {"id": "c1", "function": {"name": "get_weather", "arguments": '{"city": "深圳"}'}},
        "深圳 26 度",
        '{"ok": true}',
        "查天气任务：用 get_weather 传城市名即可一步完成",
    ]
    agent = make_agent(tmp_path, script)
    asyncio.run(agent.run("t1", "深圳天气怎么样"))
    mems = agent._memory.all()  # 后台经验吸收在 run 的 loop 内完成
    assert any(m["kind"] in ("skill", "lesson") for m in mems)
    assert any("get_weather" in m["content"] for m in mems)


def test_tortuous_absorbs_lesson(tmp_path):
    """过程曲折（反思修订过）→ lesson 记忆写入。"""
    script = [
        {"id": "c1", "function": {"name": "get_weather", "arguments": '{"city": "深圳"}'}},
        "深圳 26 度",
        '{"ok": false, "issues": ["缺湿度"]}',
        "深圳 26 度湿度 65%",
        '{"ok": true}',
        "查天气任务：别漏湿度字段，一次返回完整信息",
    ]
    agent = make_agent(tmp_path, script)
    asyncio.run(agent.run("t2", "天气"))
    mems = agent._memory.all()
    assert any(m["kind"] in ("skill", "lesson") for m in mems)  # 有经验沉淀


def test_simple_skips_absorption(tmp_path):
    """简单任务（无工具、少步）→ 不吸收不调 LLM。"""
    calls = []
    agent = make_agent(tmp_path, ["你好呀~"], on_messages=lambda m: calls.append(1))
    asyncio.run(agent.run("t3", "你好"))
    assert agent._memory.count() == 0  # 简单任务不沉淀
    assert len(calls) == 1  # 只有 llm_node 一次；absorb 未触发


def test_planner_injects_experience(tmp_path):
    """预置技能记忆 → 规划器 user 消息包含经验参考。"""
    seen = []
    script = [
        '{"needed": true, "steps": [{"goal": "查天气", "action": "get_weather"}]}',
        {"id": "c1", "function": {"name": "get_weather", "arguments": '{"city": "深圳"}'}},
        "深圳 26 度",
        '{"ok": true}',
    ]
    agent = make_agent(tmp_path, script,
                       on_messages=lambda m: seen.append("".join(x.get("content", "") for x in m if x.get("role") == "user")),
                       enable_planning=True)
    agent._memory.add("skill", "查天气用 get_weather 一步完成，别用其他工具", 4)
    asyncio.run(agent.run("t4", "深圳天气？"))
    assert any("查天气用 get_weather" in s for s in seen)  # 经验注入规划器
