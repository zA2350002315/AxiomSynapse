"""长程任务编排 + 会话持久化 测试（app/tasks.py + SQLite saver 接入）。"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import tasks  # noqa: E402
from app.agent_engine import ToolAgent  # noqa: E402
from app.memory_store import MemoryStore  # noqa: E402
from synapse_agent.llm import LLMResult  # noqa: E402
from tests.test_agent_engine import ScriptedLLM, tc  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_tasks(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "DB_PATH", tmp_path / "tasks.db")
    tasks._init(tmp_path / "tasks.db")
    yield
    tasks._init(tmp_path / "tasks.db")


class TestTasksLib:
    def test_create_progress_resume_done(self):
        t = tasks.create_task("报告", "写季度报告", ["收集数据", "分析", "成稿"], thread_id="th-1")
        assert t["done_steps"] == 0 and t["status"] == "active"
        tasks.update_progress(t["id"], 1, "数据收集完成")
        tasks.update_progress(t["id"], 2, "分析完成")
        r = tasks.resume_text(t["id"])
        assert "2/3" in r and "3. 成稿" in r  # 剩余步骤从第 3 步开始
        tasks.finish_task(t["id"])
        assert tasks.get_task(t["id"])["status"] == "done"
        assert "已完成" in tasks.resume_text(t["id"])

    def test_progress_capped_by_plan(self):
        t = tasks.create_task("t", "g", ["a", "b"])
        tasks.update_progress(t["id"], 99)
        assert tasks.get_task(t["id"])["done_steps"] == 2

    def test_list_and_status_text(self):
        tasks.create_task("甲", "g1", ["a"], thread_id="th-1")
        tasks.create_task("乙", "g2", ["a"], thread_id="th-2")
        assert len(tasks.list_tasks(thread_id="th-1")) == 1
        assert "甲" in tasks.status_text("th-1")

    def test_missing_task(self):
        assert tasks.update_progress("task-none", 1) is None
        assert "未找到" in tasks.resume_text("task-none")


class TestSessionPersistence:
    def test_restore_after_new_instance(self, tmp_path, monkeypatch):
        """跨实例：state 落盘后，新 ToolAgent 能恢复同一 thread 的消息历史。"""
        script = [tc("db_query", {"sql": "SELECT 1"}), "第一轮结束"]
        a1 = ToolAgent(api_key="x", echo=False,
                       memory=MemoryStore(str(tmp_path / "m1.db")),
                       llm_adapter=ScriptedLLM(script),
                       active_groups=[], enable_planning=False, enable_experience=False)
        # 用临时 checkpoint db（monkeypatch 类级默认路径）
        ck = tmp_path / "ck.db"
        from synapse_agent.checkpoint import SQLiteCheckpointSaver
        a1.saver = SQLiteCheckpointSaver(str(ck))
        a1._build_graph()
        out1 = asyncio.run(a1.run("mt-1", "查一下"))
        assert out1.get("reply") == "第一轮结束"
        # 等后台落盘 task 完成（_persist_session 是 fire-and-forget），再模拟重启
        async def _settle():
            while a1._bg_tasks:
                await asyncio.sleep(0.05)
        asyncio.run(_settle())

        # 新实例（模拟重启）：同一 thread 继续
        a2 = ToolAgent(api_key="x", echo=False,
                       memory=MemoryStore(str(tmp_path / "m2.db")),
                       llm_adapter=ScriptedLLM(["第二轮好了"]),
                       active_groups=[], enable_planning=False, enable_experience=False)
        a2.saver = SQLiteCheckpointSaver(str(ck))
        a2._build_graph()
        out2 = asyncio.run(a2.run("mt-1", "继续"))
        st = a2.sessions["mt-1"]
        roles = [m["role"] for m in st.messages]
        assert "user" in roles and "assistant" in roles, "重启后应恢复历史消息"
        assert out2.get("reply") == "第二轮好了"
