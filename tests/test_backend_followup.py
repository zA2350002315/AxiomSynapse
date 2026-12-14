"""Regression cases from the follow-up backend audit; no live services."""
import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.requests import Request

from app.api import chat as api_chat
from app.memory import session_io
from app.memory import session_checkpoint as sc
from app import bootstrap
from app.agent_engine import ToolAgent
from app.agent_engine.tools_mixin import ToolsMixin
from app.durable_execution.executor import TaskExecutor
from app.durable_execution.task_manager import TaskManager
from app.memory.store import MemoryStore
from synapse_agent import BaseLLMAdapter, LLMResult


def request(body, path="/api/chat", accept="application/json"):
    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}
    return Request({"type": "http", "method": "POST", "path": path,
                    "headers": [(b"content-type", b"application/json"), (b"accept", accept.encode())],
                    "query_string": b""}, receive)


def context(run):
    return SimpleNamespace(agent=SimpleNamespace(run=run, tracer=SimpleNamespace(events=lambda: [])),
                           ensure_agent=lambda: "", running={}, svc=SimpleNamespace(replay_manager=None))


@pytest.fixture(autouse=True)
def isolated_history(tmp_path, monkeypatch):
    from app.memory import chat_history
    monkeypatch.setattr(chat_history, "SHARDS_DIR", tmp_path / "history")
    monkeypatch.setattr(chat_history, "INDEX_FILE", tmp_path / "history-index.json")
    monkeypatch.setattr(chat_history, "HISTORY_FILE", tmp_path / "legacy-history.json")
    monkeypatch.setattr(chat_history, "_migrated", False)


def test_message_execution_trace_survives_history_storage():
    from app.memory import chat_history
    messages = [{"id": "a1", "role": "assistant", "content": "完成", "execution_trace": [
        {"event": "node_end", "thread_id": "thread", "node": "tool_node", "step": 1,
         "tool": {"name": "read_file", "ok": True, "calls": [{"name": "read_file", "result_preview": "结果"}]}},
    ]}]
    chat_history.save_thread("thread", "test", 1, messages)
    assert chat_history.get_thread("thread")["messages"] == messages


def test_session_api_preserves_newer_snapshots_and_deleted_threads():
    from app.api import sessions as api_sessions
    from app.memory import chat_history

    async def scenario():
        old = {"id": "thread", "title": "title", "ts": 100, "messages": []}
        newer = {**old, "ts": 200, "messages": [{"role": "assistant", "content": "new reply"}]}

        async def save(snapshot):
            response = await api_sessions.handle_session_save(request(snapshot, "/api/sessions"))
            return json.loads(response.body)["data"]

        assert (await save(newer))["status"] == "saved"
        stale = await save(old)
        assert stale["status"] == "stale"
        assert stale["thread"]["messages"] == newer["messages"]
        assert (await save({**old, "ts": 200}))["status"] == "stale"
        assert (await save(newer))["status"] == "saved"

        deleted = await api_sessions.handle_session_delete(None, "thread")
        token = json.loads(deleted.body)["data"]["restore_token"]
        chat_history.INDEX_FILE.unlink()
        assert (await save({**newer, "ts": 300}))["status"] == "deleted"
        listed = await api_sessions.handle_sessions_list(None)
        assert json.loads(listed.body)["data"] == {"threads": {}, "deleted_ids": ["thread"]}

        restored = {**newer, "ts": 300, "restore_token": token}
        assert (await save(restored))["status"] == "saved"
        assert (await save(restored))["status"] == "saved"
        assert chat_history.get_thread("thread")["messages"] == newer["messages"]
        await api_sessions.handle_session_delete(None, "thread")
        assert (await save(restored))["status"] == "deleted"

    asyncio.run(scenario())


async def frames(ctx, request_id="same", message="test"):
    return [json.loads(frame[6:]) async for frame in api_chat._chat_sse(
        None, ctx, "thread", message, "fake", request_id, "ask") if frame.startswith(b"data: ")]


@pytest.mark.parametrize("outcome", ["success", "error", "stopped", "pending"])
def test_inflight_retry_shares_execution_and_finishes(monkeypatch, outcome):
    monkeypatch.setattr(bootstrap, "_REQUEST_CACHE", {})
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def run(*args, **kwargs):
            calls.append(args)
            entered.set()
            await release.wait()
            if outcome == "error":
                raise RuntimeError("connection error")
            return {"pending": True, "tool_call": {"action": "write_file"}} if outcome == "pending" else {"reply": "OK"}
        ctx = context(run)
        first = asyncio.create_task(frames(ctx))
        await entered.wait()
        duplicate = asyncio.create_task(frames(ctx))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        if outcome == "stopped":
            await api_chat.handle_stop(request({"thread_id": "thread"}), ctx)
        else:
            release.set()
        results = await asyncio.wait_for(asyncio.gather(first, duplicate), 2)
        assert len(calls) == 1
        expected = "error" if outcome == "error" else "pending" if outcome == "pending" else "done"
        assert all(any(event["type"] == expected for event in events) for events in results)
        if outcome == "stopped":
            assert all(next(e for e in events if e["type"] == "done")["stopped"] for events in results)
        assert "thread" not in ctx.running
    asyncio.run(scenario())


def test_disconnected_retry_does_not_cancel_original(monkeypatch):
    monkeypatch.setattr(bootstrap, "_REQUEST_CACHE", {})
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        async def run(*args, **kwargs):
            entered.set()
            await release.wait()
            return {"reply": "OK"}
        ctx = context(run)
        first = asyncio.create_task(frames(ctx))
        await entered.wait()
        duplicate = asyncio.create_task(frames(ctx))
        await asyncio.sleep(0)
        duplicate.cancel()
        with pytest.raises(asyncio.CancelledError):
            await duplicate
        assert not ctx.running["thread"].cancelled()
        release.set()
        assert any(e.get("reply") == "OK" for e in await first)
    asyncio.run(scenario())


@pytest.mark.parametrize("fallback", [False, True])
def test_json_retries_share_result_and_remain_stoppable(monkeypatch, fallback):
    monkeypatch.setattr(bootstrap, "_REQUEST_CACHE", {})
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        async def run(*args, **kwargs):
            entered.set()
            await release.wait()
            return {"reply": "OK"}
        ctx = context(AsyncMock(side_effect=run))
        if fallback:
            from app.infra.http_utils import ok
            ctx.ensure_agent = lambda: "not ready"
            async def degraded(*args, **kwargs):
                await run()
                return ok({"reply": "OK", "degraded": True})
            monkeypatch.setattr(api_chat, "_fallback_chat", AsyncMock(side_effect=degraded))
        first = asyncio.create_task(api_chat._chat_json(ctx, "thread", "test", "fake", "same"))
        await entered.wait()
        duplicate = asyncio.create_task(api_chat._chat_json(ctx, "thread", "test", "fake", "same"))
        await asyncio.sleep(0)
        assert "thread" in ctx.running
        release.set()
        results = await asyncio.gather(first, duplicate)
        assert all(json.loads(r.body)["data"]["reply"] == "OK" for r in results)
        runner = api_chat._fallback_chat if fallback else ctx.agent.run
        runner.assert_awaited_once()
    asyncio.run(scenario())


def test_retry_receives_error_before_original_stream_is_closed(monkeypatch):
    monkeypatch.setattr(bootstrap, "_REQUEST_CACHE", {})
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        async def run(*args, **kwargs):
            entered.set()
            await release.wait()
            raise RuntimeError("connection error")
        ctx = context(run)
        stream = api_chat._chat_sse(None, ctx, "thread", "test", "fake", "same", "ask")
        first_frame = asyncio.create_task(anext(stream))
        await entered.wait()
        duplicate = asyncio.create_task(frames(ctx))
        await asyncio.sleep(0)
        release.set()
        assert json.loads((await first_frame)[6:])["type"] == "error"
        assert any(e["type"] == "error" for e in await asyncio.wait_for(duplicate, 1))
        await stream.aclose()
    asyncio.run(scenario())


@pytest.mark.parametrize("accept", ["application/json", "text/event-stream"])
def test_new_request_cannot_replace_active_stop_handle(monkeypatch, accept):
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)
    monkeypatch.setattr(bootstrap, "_REQUEST_CACHE", {})

    async def scenario():
        entered, cancelled = asyncio.Event(), asyncio.Event()
        async def run(*args, **kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        ctx = context(run)
        first = asyncio.create_task(api_chat._chat_json(ctx, "thread", "first", "fake", "first"))
        await entered.wait()
        original = ctx.running["thread"]
        rejected = await asyncio.wait_for(api_chat.handle_chat(request({"thread_id": "thread", "model": "fake",
            "message_id": "second", "messages": [{"role": "user", "content": "second"}]}, accept=accept), ctx), 1)
        assert rejected.status_code == 409
        assert ctx.running["thread"] is original
        await api_chat.handle_stop(request({"thread_id": "thread"}), ctx)
        assert (await first).status_code == 499
        assert cancelled.is_set()
        assert not ctx.running
    asyncio.run(scenario())


@pytest.mark.parametrize("legacy", [False, True])
def test_clear_removes_context_checkpoints_and_cache(tmp_path, monkeypatch, legacy):
    seen = []
    class Recorder(BaseLLMAdapter):
        model = "fake"
        async def chat(self, messages, **kwargs):
            seen.append(list(messages))
            return LLMResult(content="OK", model=self.model)
    engine = ToolAgent(api_key="test", model="fake", llm_adapter=Recorder(),
                       memory=MemoryStore(str(tmp_path / "memory.db")), enable_planning=False, echo=False)
    engine.enable_program_routing = False
    engine._build_graph()
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)
    monkeypatch.setattr(bootstrap, "_REQUEST_CACHE", {"thread": {"old": {"result": {"reply": "old"}}}})
    from app.models import models_config
    monkeypatch.setattr(models_config, "configured_default_model", lambda: None)

    async def scenario():
        await engine.run("thread", "Remember AUDIT_OLD_CONTEXT.", mode="ask")
        from app.memory import chat_history
        chat_history.save_thread("thread", "saved", 1, [{"role": "user", "content": "old history"}])
        await asyncio.gather(*list(engine._bg_tasks))
        ctx = context(engine.run)
        ctx.agent = engine
        if legacy:
            response = await api_chat.handle_chat(request({"thread_id": "thread", "messages": [
                {"role": "user", "content": "__clear__"}]}), ctx)
        else:
            response = await api_chat.handle_clear(request({"thread_id": "thread"}, "/api/clear"), ctx)
        assert response.status_code == 200
        assert "thread" not in engine.sessions
        assert await engine.saver.load("thread") is None
        assert await engine._step_saver.load("thread") is None
        assert sc.load_checkpoint("thread") is None
        assert "thread" not in bootstrap._REQUEST_CACHE
        assert chat_history.get_thread("thread")["messages"] == []
        await engine.run("thread", "New conversation.", mode="ask")
        assert not any("AUDIT_OLD_CONTEXT" in str(m.get("content")) for m in seen[-1])
        assert not any(m.get("content") == "__clear__" for m in seen[-1])
        await asyncio.gather(*list(engine._bg_tasks))
        engine.saver.close()
    asyncio.run(scenario())


def test_clear_waits_for_pending_checkpoint_write(tmp_path):
    engine = ToolAgent(api_key="test", memory=MemoryStore(str(tmp_path / "memory.db")), echo=False)

    async def scenario():
        from synapse_agent import SynapseState
        from synapse_agent.checkpoint import MemoryCheckpointSaver
        entered, release = asyncio.Event(), asyncio.Event()
        class SlowSaver(MemoryCheckpointSaver):
            async def save(self, tid, state):
                entered.set()
                await release.wait()
                await super().save(tid, state)
        engine.saver = SlowSaver()
        state = SynapseState(thread_id="thread")
        session_io.persist_session(engine, "thread", state)
        await entered.wait()
        clearing = asyncio.create_task(engine.clear_session("thread"))
        await asyncio.sleep(0)
        assert not clearing.done()
        release.set()
        await clearing
        assert await engine.saver.load("thread") is None
    asyncio.run(scenario())


def test_clear_cancels_active_execution_before_reset(monkeypatch):
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)
    monkeypatch.setattr(bootstrap, "_REQUEST_CACHE", {})

    async def scenario():
        entered, cancelled = asyncio.Event(), asyncio.Event()
        async def run(*args, **kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        ctx = context(run)
        async def clear(tid):
            assert cancelled.is_set()
        ctx.agent.clear_session = AsyncMock(side_effect=clear)
        running = asyncio.create_task(api_chat._chat_json(ctx, "thread", "test", "fake", "id"))
        await entered.wait()
        response = await api_chat.handle_clear(request({"thread_id": "thread"}), ctx)
        assert response.status_code == 200
        assert (await running).status_code == 499
        ctx.agent.clear_session.assert_awaited_once_with("thread")
        assert not ctx.running
    asyncio.run(scenario())


def test_eviction_keeps_active_session_and_lock(monkeypatch):
    async def scenario():
        lock = asyncio.Lock()
        await lock.acquire()
        agent = SimpleNamespace(sessions={"active": object(), "idle": object(), "new": object()},
                                _thread_locks={"active": lock}, _THREAD_LOCKS_MAX=512)
        monkeypatch.setattr(session_io, "_MAX_SESSIONS", 2)
        session_io.prune_sessions(agent, "new")
        assert "active" in agent.sessions and "idle" not in agent.sessions
        assert ToolsMixin._lock_for(agent, "active") is lock
        lock.release()
    asyncio.run(scenario())


def test_eviction_keeps_lock_with_awakened_waiter(monkeypatch):
    async def scenario():
        lock = asyncio.Lock()
        await lock.acquire()
        waiter = asyncio.create_task(lock.acquire())
        await asyncio.sleep(0)
        lock.release()
        assert not lock.locked()
        agent = SimpleNamespace(sessions={"active": object(), "idle": object(), "new": object()},
                                _thread_locks={"active": lock}, _THREAD_LOCKS_MAX=1)
        monkeypatch.setattr(session_io, "_MAX_SESSIONS", 2)
        session_io.prune_sessions(agent, "new")
        assert "active" in agent.sessions
        ToolsMixin._lock_for(agent, "another")
        assert agent._thread_locks["active"] is lock
        await waiter
        lock.release()
    asyncio.run(scenario())


def test_recovery_failure_does_not_report_success(monkeypatch, _isolated_checkpoint):
    from app.api import session_recovery as api_session_recovery
    store = sc.get_store()
    store.upsert(sc.SessionCheckpoint(thread_id="thread", status=sc.SessionStatus.INTERRUPTED))
    monkeypatch.setattr(store, "mark_recovered", Mock(side_effect=sqlite3.OperationalError("database locked")))
    response = asyncio.run(api_session_recovery.handle_recover_session(
        None, "thread", SimpleNamespace(user_id="local", user_role="admin")))
    assert response.status_code == 503
    assert json.loads(response.body)["ok"] is False
    assert store.get("thread").status == sc.SessionStatus.INTERRUPTED


def test_durable_recovery_includes_old_pending_and_multiple_pages(tmp_path, monkeypatch):
    manager = TaskManager(str(tmp_path / "durable.db"))
    executor = TaskExecutor(manager)
    with manager._get_conn() as conn:
        conn.executemany("INSERT INTO tasks(task_id,status,input,created_at,updated_at,metadata) VALUES(?,?,'{}',?,?,'{}')",
            [(f"pending-{i}", "pending", i, i) for i in range(1001)] +
            [(f"done-{i}", "completed", 2000+i, 2000+i) for i in range(1000)] +
            [("interrupted", "running", 4000, 4000), ("paused", "paused", 4001, 4001)])
    scheduled = []
    monkeypatch.setattr(executor, "_schedule", scheduled.append)
    assert asyncio.run(executor.recover_on_startup()) == 1002
    assert set(scheduled) == {f"pending-{i}" for i in range(1001)} | {"interrupted"}
    assert manager.get_task("paused").status.value == "paused"


def test_engine_startup_recovers_durable_after_initialization(monkeypatch):
    import threading
    executor = SimpleNamespace(recover_on_startup=AsyncMock(return_value=2))
    agent = SimpleNamespace(start=AsyncMock(return_value=[]), registry=object(), scan_programs_dir=Mock())
    monkeypatch.setattr(bootstrap, "AGENT", agent)
    monkeypatch.setattr(bootstrap, "AGENT_STARTED", False)
    monkeypatch.setattr(bootstrap, "AGENT_START_ERROR", None)
    monkeypatch.setattr(bootstrap, "init_all_integrations", lambda *a, **kw: {"durable_execution": {"task_executor": executor}})
    monkeypatch.setattr(bootstrap, "run_async", asyncio.run)
    monkeypatch.setattr(bootstrap, "WORKERS", SimpleNamespace(sync=AsyncMock(), running=lambda: []))
    monkeypatch.setattr(bootstrap, "load_workers", lambda: [])
    monkeypatch.setattr(threading, "Thread", Mock())
    monkeypatch.setattr(bootstrap, "A2ARegistry", Mock())
    import app.plugins
    monkeypatch.setattr(app.plugins, "get_plugin_manager", lambda **kw: SimpleNamespace(set_registry=lambda _: None, discover=lambda: []))
    assert bootstrap.ensure_agent() == ""
    executor.recover_on_startup.assert_awaited_once()
