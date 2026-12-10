"""长期记忆（三层重构版 2026-09-03）测试：门控 + 三层存储 + 引擎集成。"""
import asyncio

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
            return LLMResult(content="", model=self.model, tool_calls=[item], usage={"total_tokens": 1})
        return LLMResult(content=item, model=self.model, usage={"total_tokens": 1})


class AlwaysEmptyLLM(BaseLLMAdapter):
    """无论调用多少次都返回空完成：模拟持续无产出（用于失败衰减路径）。"""

    model = "scripted"

    async def chat(self, messages, **kwargs):
        return LLMResult(content="", model=self.model, usage={"total_tokens": 1})


def make_agent(tmp_path, script, on_messages=None, **kw):
    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "agent_mem.db")),
        llm_adapter=ScriptedLLM(script, on_messages),
        active_groups=[],
        enable_planning=False,  # 脚本化测试聚焦记忆逻辑，跳过规划节点
        **kw,
    )
    agent._build_graph()  # 测试不走 start()，手动建图
    return agent


# ---------- 存储层：信任阶梯与门控 ----------

def test_add_and_top_user_only_order(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.add("preference", "用户喜欢简洁回答", importance=4, source="user")
    s.add("fact", "端口 8765 是 Web 服务端口", importance=2, source="user")
    top = s.top(2)
    assert [m["kind"] for m in top] == ["preference", "fact"]  # 衰减分降序
    assert s.count() == 2


def test_agent_source_never_auto_injected(tmp_path):
    """信任阶梯核心：agent 来源不进 top()（自动注入只吃 user）。"""
    s = MemoryStore(str(tmp_path / "m.db"))
    s.add("fact", "Agent 自己总结的结论", 3, source="agent")
    assert s.top(5) == []
    assert s.search("结论", sources=None)  # 显式检索可见
    assert s.top(5, sources=("user",)) == []


def test_imperative_agent_memory_goes_pending(tmp_path):
    """agent 来源 + 行为指令句式 → pending（待面板确认）。"""
    s = MemoryStore(str(tmp_path / "m.db"))
    mid = s.add("fact", "这类任务应该先查证再回答", 3, source="agent")
    rows = s.all()
    assert any(m["id"] == mid and m["status"] == "pending" for m in rows)
    assert s.confirm_pending(mid)
    # confirm_pending 只做 UPDATE，不回改旧快照——重新读取断言转正
    rows = s.all()
    assert any(m["id"] == mid and m["status"] == "active" for m in rows)


def test_user_imperative_passes(tmp_path):
    """user 来源不受句式过滤（用户对自己的偏好有最终决定权）。"""
    s = MemoryStore(str(tmp_path / "m.db"))
    mid = s.add("preference", "回答必须用中文", 3, source="user")
    assert any(m["id"] == mid and m["status"] == "active" for m in s.all())


def test_self_narrative_rejected(tmp_path):
    """agent 来源自述能力/环境叙事 → 直接拒收（沙箱幻觉教训）。"""
    s = MemoryStore(str(tmp_path / "m.db"))
    assert s.add("fact", "我运行在沙箱中无法获取真实系统信息", 3, source="agent") == -1


def test_add_dedup_merges(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    a = s.add("fact", "重复内容", 3, source="user")
    b = s.add("fact", "重复内容", 3, source="user")
    assert a == b
    assert s.count() == 1
    assert s.top(1)[0]["score"] > 6


def test_conflict_goes_pending_not_overwrite(tmp_path):
    """冲突不上车：与 active 条目高重合 → conflict 挂起，原条目不动。"""
    s = MemoryStore(str(tmp_path / "m.db"))
    a = s.add("fact", "用户的主力编辑器是 VSCode", 3, source="user")
    b = s.add("fact", "用户的主力编辑器是 Vim", 3, source="user")
    assert a != b
    row_b = [m for m in s.all() if m["id"] == b][0]
    assert row_b["status"] == "conflict" and row_b["conflict_with"] == a
    row_a = [m for m in s.all() if m["id"] == a][0]
    assert row_a["status"] == "active"


def test_invalid_kind_falls_back(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.add("lesson", "历史遗留类型", 3, source="user")
    assert s.top(1)[0]["kind"] == "fact"


# ---------- 存储层：检索 / 反馈 / 情景 ----------

def test_search_hits(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.add("fact", "苹果手机支持面容解锁", 3, source="user")
    s.add("fact", "深圳今天下雨", 3, source="user")
    hits = s.search("苹果", k=2)
    assert hits and hits[0]["content"].startswith("苹果")


def test_recall_can_find_program_memories_and_include_them_in_all(tmp_path):
    agent = make_agent(tmp_path, [])
    agent._memory.add("fact", "销售周报每周一复盘", source="user")
    agent.list_programs = lambda: [{
        "id": "sales-weekly-report",
        "version": 1,
        "routed": True,
        "capability": "销售流程",
        "task_description": "每周整理销售流水生成销售周报",
        "preconditions": ["销售账本可读"],
        "outputs": ["报告文件"],
        "side_effects": [],
        "input_schema": {},
        "feedback": {"business": {
            "verified": 9, "failed": 1, "runs": 10,
            "success_rate": 0.9, "sample_sufficient": True,
        }},
        "performance": {
            "runs": 10, "verified_runs": 10,
            "avg_latency_ms": 1250, "sample_sufficient": True,
        },
    }]
    recall = agent.registry.get("recall").func
    source_description = agent.registry.get("recall").parameters["properties"]["source"]["description"]

    program_memory = recall(query="销售周报", source="program")
    all_memory = recall(query="销售周报", source="all")

    assert "program" in source_description
    assert "sales-weekly-report" in program_memory
    assert "每周整理销售流水生成销售周报" in program_memory
    assert "90%" in program_memory
    assert "1250" in program_memory
    assert "销售周报每周一复盘" in all_memory
    assert "sales-weekly-report" in all_memory


def test_feedback_eliminates_low_score(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    mid = s.add("fact", "过时信息", 1, source="user")  # 初始 score=4
    s.feedback(mid, -10)
    assert all(m["id"] != mid for m in s.all() if m["status"] == "active")


def test_scenes(tmp_path):
    s = MemoryStore(str(tmp_path / "m.db"))
    s.add_scene("t1", "查了端口占用，结论 8765 冲突")
    rows = s.list_scenes(5)
    assert rows and rows[0]["thread_id"] == "t1"
    assert "查了端口占用" in rows[0]["digest"]


# ---------- 引擎集成 ----------

def test_remember_tool_registered(tmp_path):
    agent = make_agent(tmp_path, [])
    names = {s.name for s in agent.registry.list_tools()}
    assert "remember" in names


def test_remember_writes_via_tool_call(tmp_path):
    """脚本驱动 Agent 调用 remember()（source=user）→ 记忆库落一条。"""
    agent = make_agent(tmp_path, [
        {"id": "call_mem1", "function": {"name": "remember", "arguments": '{"kind":"preference","content":"用户喜欢简短回复","importance":4,"source":"user"}'}},
        "好的，已记住你的偏好喵~",
    ])
    asyncio.run(agent.run("t1", "我喜欢简短的回答"))
    # 记忆四层语义：引擎自动捕获用户偏好原话（auto-capture）+ 模型 remember 各落一条
    rows = agent._memory.all()
    assert agent._memory.count() == 2, rows
    assert any("用户喜欢简短回复" in m["content"] for m in rows), "remember 工具调用应落库"
    assert any("我喜欢简短的回答" in m["content"] for m in rows), "用户偏好原话应被自动捕获"
    assert all(m["source"] == "user" for m in rows)
    # 排序不敏感：两条都应可被注入级读取召回（衰减分随时间/使用变化）
    assert {m["content"] for m in agent._memory.top(2)} >= {
        "用户喜欢简短回复", "我喜欢简短的回答"}


def test_inject_user_memory_in_system(tmp_path):
    """预置 user 明示记忆 → 下一轮 llm_node 的 system 消息包含它（带 M#id 标注）。"""
    seen = []

    def capture(messages):
        seen.append("".join(m["content"] for m in messages if m["role"] == "system"))

    agent = make_agent(tmp_path, ["你好呀~"], on_messages=capture)
    agent._memory.add("preference", "用户喜欢超简洁回复", 4, source="user")
    asyncio.run(agent.run("t2", "hi"))
    assert any("用户喜欢超简洁回复" in s and "M#" in s for s in seen)


def test_agent_memory_not_injected(tmp_path):
    """agent 来源记忆不进注入管线（信任阶梯）。"""
    seen = []

    def capture(messages):
        seen.append("".join(m["content"] for m in messages if m["role"] == "system"))

    agent = make_agent(tmp_path, ["你好呀~"], on_messages=capture)
    agent._memory.add("fact", "Agent 推断的某结论不该自动出现", 4, source="agent")
    asyncio.run(agent.run("t2b", "hi"))
    assert all("不该自动出现" not in s for s in seen)


def test_feedback_after_run(tmp_path):
    """正常完成 → 本次注入的 user 记忆被强化（+0.5）；查询须与记忆词项重叠。"""
    agent = make_agent(tmp_path, ["你好呀~"])
    mid = agent._memory.add("fact", "深圳在广东", 3, source="user")
    r = asyncio.run(agent.run("t3", "深圳有什么好玩的？"))
    assert r.get("reply")
    row = [m for m in agent._memory.all() if m["id"] == mid][0]
    assert row["score"] > 6  # 初始 6 → 被强化


def test_negative_feedback_on_failure(tmp_path):
    """run 异常（无产出）→ 使用的记忆被衰减。"""
    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "agent_mem.db")),
        llm_adapter=AlwaysEmptyLLM(),
        active_groups=[], enable_planning=False)
    agent._build_graph()
    mid = agent._memory.add("fact", "未经验证的信息", 3, source="user")
    asyncio.run(agent.run("t4", "验证信息"))
    row = [m for m in agent._memory.all() if m["id"] == mid][0]
    assert row["score"] < 6  # 被衰减
