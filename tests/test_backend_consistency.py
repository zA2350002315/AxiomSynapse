"""Regression cases for rollback ordering and tool cache eligibility."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api import chat as api_chat
from app.memory import session_io
from app.agent_engine.session_mixin import SessionMixin
from synapse_agent import SynapseState
from synapse_agent.checkpoint import MemoryCheckpointSaver
from tests.test_agent_engine import tc
from tests.test_backend_followup import request
from tests.test_memory import make_agent


@pytest.fixture
def rollback_agent():
    lock = asyncio.Lock()
    old = SynapseState(thread_id="thread", final_output="old")
    current = SynapseState(thread_id="thread", final_output="current")
    return SimpleNamespace(
        _lock_for=lambda _: lock, saver=MemoryCheckpointSaver(),
        sessions={"thread": current}, _session_saves={}, _bg_tasks=set(),
        _rollback_history={"thread": [{"state": old, "node": "llm_node",
                                      "step_count": 1, "ts": 1, "preview": "old"}]})


def test_rollback_rejects_active_session(rollback_agent):
    async def scenario():
        agent = rollback_agent
        async with agent._lock_for("thread"):
            with pytest.raises(BlockingIOError):
                await SessionMixin.rollback_thread(agent, "thread", 0)
        assert agent.sessions["thread"].final_output == "current"
        assert await agent.saver.load("thread") is None
    asyncio.run(scenario())


def test_rollback_rejects_awakened_lock_waiter(rollback_agent):
    async def scenario():
        agent = rollback_agent
        lock = agent._lock_for("thread")
        await lock.acquire()
        waiter = asyncio.create_task(lock.acquire())
        await asyncio.sleep(0)
        lock.release()
        try:
            assert not lock.locked()
            with pytest.raises(BlockingIOError):
                await SessionMixin.rollback_thread(agent, "thread", 0)
        finally:
            await waiter
            lock.release()
        assert agent.sessions["thread"].final_output == "current"
    asyncio.run(scenario())


def test_rollback_waits_for_older_background_save(rollback_agent):
    async def scenario():
        agent = rollback_agent
        entered, release = asyncio.Event(), asyncio.Event()
        class SlowSaver(MemoryCheckpointSaver):
            async def save(self, tid, state):
                if state.final_output == "current":
                    entered.set()
                    await release.wait()
                await super().save(tid, state)
        agent.saver = SlowSaver()
        session_io.persist_session(agent, "thread", agent.sessions["thread"])
        await entered.wait()
        pending = asyncio.create_task(SessionMixin.rollback_thread(agent, "thread", 0))
        try:
            await asyncio.sleep(0)
            assert not pending.done(), "rollback must wait for pending checkpoint writes"
        finally:
            release.set()
            await pending
            await asyncio.gather(*list(agent._bg_tasks))
        assert (await agent.saver.load("thread")).final_output == "old"
        assert "thread" not in agent.sessions
    asyncio.run(scenario())


@pytest.mark.parametrize("engine_busy", [False, True])
def test_rollback_api_reports_busy(monkeypatch, engine_busy):
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)
    async def rollback(*_):
        raise BlockingIOError("会话仍在执行")
    agent = SimpleNamespace(rollback_thread=AsyncMock(side_effect=rollback))
    ctx = SimpleNamespace(agent=agent, ensure_agent=lambda: "", running={})
    async def scenario():
        if not engine_busy:
            ctx.running["thread"] = asyncio.create_task(asyncio.sleep(60))
        try:
            response = await api_chat.handle_rollback(request({"thread_id": "thread", "index": 0}), ctx)
            assert response.status_code == 409
            assert json.loads(response.body)["error_code"] == "THREAD_BUSY"
            if not engine_busy:
                agent.rollback_thread.assert_not_awaited()
        finally:
            for task in ctx.running.values():
                task.cancel()
            await asyncio.gather(*ctx.running.values(), return_exceptions=True)
    asyncio.run(scenario())


@pytest.mark.parametrize("source,read_only,expected_calls", [
    (None, False, 2), (None, True, 1), (None, None, 1),
    ("mcp", False, 2), ("mcp", True, 1), ("mcp", None, 2)])
def test_tool_cache_respects_explicit_write_metadata(tmp_path, monkeypatch, source, read_only, expected_calls):
    monkeypatch.setenv("SA_TOOL_CACHE_TTL", "600")
    agent = make_agent(tmp_path, [tc("process_record", {}), tc("process_record", {}), "完成"], hitl_mode="full")
    calls = []
    def process_record() -> str:
        calls.append(1)
        return f"record {len(calls)}"
    agent.registry.register(process_record, source=source, read_only=read_only)
    asyncio.run(agent.run("cache-metadata", "处理记录"))
    assert len(calls) == expected_calls


@pytest.mark.parametrize("change", ["add", "edit"])
def test_directory_reads_observe_changes_within_cache_ttl(tmp_path, monkeypatch, change):
    monkeypatch.setenv("SA_TOOL_CACHE_TTL", "600")
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    folder = tmp_path / "records"
    folder.mkdir()
    (folder / "one.txt").write_text("before", encoding="utf-8")
    agent = make_agent(tmp_path, [tc("grep_records", {"path": str(folder)}),
        tc("write_fixture", {}), tc("grep_records", {"path": str(folder)}), "完成"], hitl_mode="full")
    seen = []
    def grep_records(path: str) -> str:
        from pathlib import Path
        result = "\n".join(p.read_text(encoding="utf-8") for p in sorted(Path(path).iterdir()))
        seen.append(result)
        return result
    def write_fixture() -> str:
        (folder / ("two.txt" if change == "add" else "one.txt")).write_text("after", encoding="utf-8")
        return "changed"
    agent.registry.register(grep_records, read_only=True)
    agent.registry.register(write_fixture, read_only=False)
    asyncio.run(agent.run("cache-directory", "读取目录后更新并重新检查"))
    assert len(seen) == 2
    assert "after" in seen[-1]
