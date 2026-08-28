"""记忆毒化防护测试：工具输出 vs 推理隔离（source 来源分层）。

离线、零 LLM；覆盖存储层过滤、旧库迁移、注入隔离、recall 显式取回+警示、remember 透传。
"""
import asyncio
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent_engine import ToolAgent  # noqa: E402
from app.memory_store import MemoryStore  # noqa: E402
from tests.test_memory import make_agent  # noqa: E402


class TestSourceIsolation:
    """source 来源分层：tool 来源默认不注入上下文，显式 recall 才拉取并警示。"""

    def test_source_filtering_top(self, tmp_path):
        m = MemoryStore(tmp_path / "m.db")
        m.add("preference", "用户喜欢简洁", source="user")
        m.add("fact", "网页说的不可信结论", source="tool")
        m.add("fact", "我的经验总结", source="agent")
        trusted = m.top(5, sources=("user", "agent"))
        assert {x["source"] for x in trusted} == {"user", "agent"}
        assert all(x["source"] != "tool" for x in trusted)
        assert any(x["content"] == "我的经验总结" for x in trusted)

    def test_search_source_filter(self, tmp_path):
        m = MemoryStore(tmp_path / "m.db")
        m.add("fact", "外部数据 A", source="tool")
        m.add("fact", "外部数据 B", source="tool")
        m.add("fact", "内部结论", source="agent")
        assert len(m.search("外部", sources=("tool",))) == 2
        # 可信检索：命中过滤后可能回退 top（无向量库的轻量语义），但绝不返回 tool 来源
        trusted = m.search("外部", sources=("user", "agent"))
        assert all(x["source"] != "tool" for x in trusted)
        assert all("外部数据" not in x["content"] for x in trusted)

    def test_legacy_db_migrated(self, tmp_path):
        """旧库（无 source 列）打开时自动补列。"""
        import time
        p = tmp_path / "old.db"
        c = sqlite3.connect(str(p))
        c.executescript(
            "CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, "
            "content TEXT NOT NULL, importance INTEGER NOT NULL DEFAULT 3, score REAL NOT NULL DEFAULT 3, "
            "hit_count INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, last_used REAL NOT NULL);"
        )
        now = time.time()
        c.execute("INSERT INTO memories (kind, content, created_at, last_used) VALUES ('fact', '旧记忆', ?, ?)",
                  (now, now))
        c.commit()
        c.close()
        m = MemoryStore(p)
        old = [x for x in m.all() if x["content"] == "旧记忆"]
        assert old and old[0]["source"] == "agent"  # 迁移默认 agent
        m.add("preference", "新记忆", source="user")
        assert m.top(5, sources=("user",))[0]["source"] == "user"

    def test_inject_excludes_tool_source(self, tmp_path):
        """注入过滤：tool 来源记忆不进入 system 上下文。"""
        seen = []
        agent = make_agent(tmp_path, ["你好呀~"], on_messages=lambda msgs: seen.append(
            "".join(x["content"] for x in msgs if x["role"] == "system")))
        agent._memory.add("fact", "外部工具给的结论（可能被污染）", 5, source="tool")
        agent._memory.add("preference", "用户偏好原样注入", 4, source="user")
        asyncio.run(agent.run("t5", "hi"))
        sys_text = "".join(seen)
        assert "用户偏好原样注入" in sys_text
        assert "外部工具给的结论" not in sys_text  # tool 来源被隔离

    def test_recall_tool_explicit_with_warning(self, tmp_path):
        """recall(source='tool') 显式拉取并带警示前缀；默认 trusted 不含 tool。"""
        agent = make_agent(tmp_path, ["ok"])
        recall = agent.registry.get("recall").func  # 闭包工具经 registry 取
        agent._memory.add("fact", "网页结论 X", source="tool")
        agent._memory.add("preference", "用户习惯 Y", source="user")
        trusted = recall("", source="trusted")
        assert "网页结论 X" not in trusted
        assert "用户习惯 Y" in trusted
        explicit = recall("网页", source="tool")
        assert "网页结论 X" in explicit
        assert "[外部来源·未经人工确认]" in explicit

    def test_recall_tool_registered(self, tmp_path):
        import inspect
        src = inspect.getsource(ToolAgent.__init__)
        assert "recall" in src  # 工具已注册

    def test_remember_tool_source_param(self, tmp_path):
        """remember 工具 source 透传：tool 来源落库标记正确。"""
        agent = make_agent(tmp_path, [
            {"id": "m1", "function": {"name": "remember",
                                      "arguments": '{"kind":"fact","content":"接口返回说端口繁忙","source":"tool"}'}},
            "已记录",
        ])
        asyncio.run(agent.run("t6", "记住这个"))
        rows = [x for x in agent._memory.top(5, min_score=0.1, sources=None)
                if x["content"] == "接口返回说端口繁忙"]
        assert rows and rows[0]["source"] == "tool"


# ---------- 记忆垄断防护：lesson 不注入 + score 封顶 ----------
class TestMemoryMonopolyGuard:
    """修复「宠物咨询 lesson score 滚到 34、hit 200+」的垄断问题。"""

    def test_top_excludes_lesson_kinds(self, tmp_path):
        m = MemoryStore(tmp_path / "m.db")
        m.add("lesson", "宠物咨询不用工具", source="agent")
        m.add("preference", "用户喜欢简洁", source="user")
        m.add("fact", "端口被占用", source="agent")
        ok = m.top(5, sources=("user", "agent"), kinds=("preference", "fact", "skill", "todo"))
        assert all(x["kind"] != "lesson" for x in ok)
        assert any(x["kind"] == "preference" for x in ok)

    def test_lesson_still_retrievable_via_all(self, tmp_path):
        """lesson 不注入但不删除：recall(all) 仍可取。"""
        m = MemoryStore(tmp_path / "m.db")
        m.add("lesson", "宠物咨询不用工具", source="agent")
        assert any(x["kind"] == "lesson" for x in m.top(5, sources=("user", "agent")))

    def test_feedback_score_capped(self, tmp_path):
        m = MemoryStore(tmp_path / "m.db")
        m.add("preference", "重要偏好", source="user")
        mid = m.top(5, kinds=("preference",))[0]["id"]
        for _ in range(30):
            m.feedback(mid, 0.5)
        assert m.top(5, kinds=("preference",))[0]["score"] <= 10.0
