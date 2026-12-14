"""会话异常恢复机制测试（任务5）。

覆盖：
1. 检查点元数据 CRUD（save/load/list/delete）
2. 启动恢复检测（running → interrupted）
3. 状态机流转（running → completed / interrupted → recovered / discarded）
4. 幂等性字段（last_tool_call_id / has_pending_effects）
5. Agent 引擎集成：跑一轮后检查点落盘
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.memory import session_checkpoint as sc
from app.memory.session_checkpoint import (
    SessionCheckpoint, SessionCheckpointStore, SessionStatus,
)


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    """每个测试独立的 checkpoint DB，避免串台。"""
    db = str(tmp_path / "session_checkpoints.db")
    monkeypatch.setattr(sc, "_store", None)
    # 直接构造隔离 store
    store = SessionCheckpointStore(db)
    monkeypatch.setattr(sc, "_store", store)
    yield store
    # 清理
    monkeypatch.setattr(sc, "_store", None)


# ============================================================================
# 1. 检查点元数据 CRUD
# ============================================================================

class TestCheckpointCRUD:
    def test_save_and_load(self, _isolated_store):
        cp = SessionCheckpoint(
            thread_id="t-001",
            status=SessionStatus.RUNNING,
            summary="写报告",
            message_count=5,
        )
        _isolated_store.upsert(cp)
        loaded = _isolated_store.get("t-001")
        assert loaded is not None
        assert loaded.thread_id == "t-001"
        assert loaded.status == "running"
        assert loaded.summary == "写报告"
        assert loaded.message_count == 5

    def test_update_in_place(self, _isolated_store):
        """增量更新：同 thread_id upsert 保留 created_at。"""
        cp = SessionCheckpoint(thread_id="t-002", status=SessionStatus.RUNNING)
        _isolated_store.upsert(cp)
        first_created = _isolated_store.get("t-002").created_at

        import time
        time.sleep(0.01)
        cp2 = SessionCheckpoint(
            thread_id="t-002", status=SessionStatus.COMPLETED,
            message_count=10,
        )
        # 模拟便捷函数的增量逻辑
        existing = _isolated_store.get("t-002")
        existing.status = SessionStatus.COMPLETED
        existing.message_count = 10
        _isolated_store.upsert(existing)

        loaded = _isolated_store.get("t-002")
        assert loaded.status == "completed"
        assert loaded.message_count == 10
        assert loaded.created_at == first_created  # created_at 不变

    def test_delete(self, _isolated_store):
        cp = SessionCheckpoint(thread_id="t-003", status=SessionStatus.RUNNING)
        _isolated_store.upsert(cp)
        assert _isolated_store.get("t-003") is not None
        assert _isolated_store.delete("t-003") is True
        assert _isolated_store.get("t-003") is None
        assert _isolated_store.delete("t-003") is False

    def test_get_nonexistent(self, _isolated_store):
        assert _isolated_store.get("nonexistent") is None


# ============================================================================
# 2. 启动恢复检测
# ============================================================================

class TestStartupRecovery:
    def test_mark_interrupted_all_running(self, _isolated_store):
        """所有 running 状态 → interrupted。"""
        for tid in ("r1", "r2", "r3"):
            _isolated_store.upsert(SessionCheckpoint(
                thread_id=tid, status=SessionStatus.RUNNING))
        # 一个已完成的不应被改动
        _isolated_store.upsert(SessionCheckpoint(
            thread_id="done", status=SessionStatus.COMPLETED))

        n = _isolated_store.mark_interrupted_all_running()
        assert n == 3
        for tid in ("r1", "r2", "r3"):
            assert _isolated_store.get(tid).status == "interrupted"
        assert _isolated_store.get("done").status == "completed"

    def test_list_interrupted(self, _isolated_store):
        for tid, st in [("a", "interrupted"), ("b", "running"), ("c", "completed")]:
            _isolated_store.upsert(SessionCheckpoint(
                thread_id=tid, status=st))
        scs = _isolated_store.list_by_status([SessionStatus.INTERRUPTED])
        assert len(scs) == 1
        assert scs[0].thread_id == "a"


# ============================================================================
# 3. 便捷函数（sc.mark_running / mark_completed / list_interrupted_sessions）
# ============================================================================

class TestConvenienceAPI:
    def test_mark_running_and_completed(self, _isolated_store):
        """便捷函数 mark_running / mark_completed。"""
        class FakeState:
            messages = [{"role": "user"}] * 3

        sc.mark_running("t-100", FakeState(), summary="测试")
        cp = sc.load_checkpoint("t-100")
        assert cp is not None
        assert cp.status == "running"
        assert cp.summary == "测试"
        assert cp.message_count == 3

        sc.mark_completed("t-100", FakeState())
        cp = sc.load_checkpoint("t-100")
        assert cp.status == "completed"

    def test_list_interrupted_sessions(self, _isolated_store):
        sc.save_checkpoint("t-200", type("S", (), {"messages": []})(),
                           status=SessionStatus.INTERRUPTED, summary="中断1")
        sc.save_checkpoint("t-201", type("S", (), {"messages": []})(),
                           status=SessionStatus.COMPLETED, summary="完成")
        sc.save_checkpoint("t-202", type("S", (), {"messages": []})(),
                           status=SessionStatus.RECOVERED, summary="已恢复")
        sessions = sc.list_interrupted_sessions()
        assert len(sessions) == 1
        assert sessions[0]["thread_id"] == "t-200"
        assert sessions[0]["summary"] == "中断1"

    def test_delete_checkpoint(self, _isolated_store):
        sc.save_checkpoint("t-300", type("S", (), {"messages": []})(),
                           status=SessionStatus.RUNNING)
        assert sc.load_checkpoint("t-300") is not None
        assert sc.delete_checkpoint("t-300") is True
        assert sc.load_checkpoint("t-300") is None


# ============================================================================
# 4. 幂等性字段
# ============================================================================

class TestIdempotency:
    def test_last_tool_call_id(self, _isolated_store):
        """记录最后完成的工具调用 ID。"""
        class FakeState:
            messages = []
        sc.save_checkpoint("t-400", FakeState(),
                           last_tool_call_id="call_abc_123",
                           has_pending_effects=True)
        cp = sc.load_checkpoint("t-400")
        assert cp.last_tool_call_id == "call_abc_123"
        assert cp.has_pending_effects is True

    def test_metadata_preserved(self, _isolated_store):
        """metadata 字段 JSON 序列化/反序列化。"""
        cp = SessionCheckpoint(
            thread_id="t-401",
            status=SessionStatus.RUNNING,
            metadata={"model": "gpt-4o", "steps": 5},
        )
        _isolated_store.upsert(cp)
        loaded = _isolated_store.get("t-401")
        assert loaded.metadata["model"] == "gpt-4o"
        assert loaded.metadata["steps"] == 5


# ============================================================================
# 5. Agent 引擎集成（跑一轮后检查点落盘）
# ============================================================================

class TestAgentIntegration:
    def test_run_creates_checkpoint(self, tmp_path, monkeypatch):
        """跑一轮 agent 后，检查点应被标记为 completed。"""
        from app.agent_engine import ToolAgent
        from app.memory.store import MemoryStore
        from tests.test_agent_engine import ScriptedLLM

        # 隔离 checkpoint DB
        ck_db = str(tmp_path / "ck.db")
        rec_db = str(tmp_path / "session_checkpoints.db")
        monkeypatch.setattr(sc, "_store", SessionCheckpointStore(rec_db))

        engine = ToolAgent(
            api_key="x", echo=False,
            memory=MemoryStore(str(tmp_path / "m.db")),
            llm_adapter=ScriptedLLM(["你好！"]),
            active_groups=[], enable_planning=False,
        )
        from synapse_agent.checkpoint import SQLiteCheckpointSaver
        engine.saver = SQLiteCheckpointSaver(ck_db)
        engine._build_graph()

        out = asyncio.run(engine.run("integ-1", "你好"))
        assert out.get("reply") == "你好！"

        # 等后台落盘
        asyncio.run(_settle(engine))

        # 验证检查点标记为 completed
        cp = sc.load_checkpoint("integ-1")
        assert cp is not None, "应创建检查点"
        assert cp.status == "completed", f"应为 completed，实际 {cp.status}"

    def test_simulate_crash_then_recover(self, tmp_path, monkeypatch):
        """模拟崩溃：running 状态 → 启动检测标记 interrupted → API recover。"""
        from app.agent_engine import ToolAgent
        from app.memory.store import MemoryStore
        from tests.test_agent_engine import ScriptedLLM

        rec_db = str(tmp_path / "session_checkpoints.db")
        monkeypatch.setattr(sc, "_store", SessionCheckpointStore(rec_db))

        # 1. 模拟崩溃前：会话处于 running（消息中途）
        sc.save_checkpoint("crash-1", type("S", (), {"messages": []})(),
                           status=SessionStatus.RUNNING,
                           last_tool_call_id="call_pending_xyz")

        # 2. 模拟启动检测
        n = sc.mark_interrupted_on_startup()
        assert n == 1

        # 3. 列出 interrupted 会话
        interrupted = sc.list_interrupted_sessions()
        assert len(interrupted) == 1
        assert interrupted[0]["thread_id"] == "crash-1"

        # 4. 模拟 API recover：把 interrupted → recovered
        cp = sc.load_checkpoint("crash-1")
        cp.status = SessionStatus.RECOVERED
        sc.get_store().upsert(cp)

        cp = sc.load_checkpoint("crash-1")
        assert cp.status == "recovered"
        assert sc.list_interrupted_sessions() == []

        # 5. 模拟 API discard：删除检查点
        assert sc.delete_checkpoint("crash-1") is True
        assert sc.load_checkpoint("crash-1") is None


async def _settle(engine):
    """等待后台任务完成。"""
    deadline = 5.0
    waited = 0.0
    while engine._bg_tasks and waited < deadline:
        await asyncio.sleep(0.05)
        waited += 0.05
