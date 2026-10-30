import asyncio

import pytest

from app.collaboration_v2.session import CollaborationSession
from app.collaboration_v2.agent import AgentInstance
from app.collaboration_v2.types import CollabMessage, PRESET_ROLES


def test_full_transcript_preserves_latest_instructions_without_marking_unprocessed():
    agent = AgentInstance("leader", PRESET_ROLES["leader"], "thread")
    agent.memory.add_message(CollabMessage(msg_id="old", session_id="thread", sender_type="human", content="a" * 7000))
    agent.memory.add_message(CollabMessage(msg_id="new", session_id="thread", sender_type="human", content="LATEST_INSTRUCTION"))
    prompt = agent._build_engine_user_message()
    assert "LATEST_INSTRUCTION" in prompt
    assert "new" not in agent._seen_msg_ids


def test_failed_engine_call_keeps_unprocessed_context_for_retry(monkeypatch):
    import app.bootstrap as bootstrap
    monkeypatch.setattr(bootstrap, "_LOOP", None)
    monkeypatch.setattr(bootstrap, "ensure_agent", lambda: None)
    class Engine:
        tracer = None
        def __init__(self): self.prompts = []
        def set_thread_tool_groups(self, *_args): pass
        def set_thread_no_plan(self, *_args): pass
        async def run(self, _thread, message, **_kwargs):
            self.prompts.append(message)
            return {"error": "network"} if len(self.prompts) == 1 else {"reply": "ok"}
    engine = Engine()
    monkeypatch.setattr(bootstrap, "AGENT", engine)
    async def scenario():
        agent = AgentInstance("leader", PRESET_ROLES["leader"], "thread")
        agent.memory.add_message(CollabMessage(msg_id="new", session_id="thread", sender_type="human", content="latest request"))
        assert "[出错]" in await agent._run_via_engine()
        assert "new" not in agent._seen_msg_ids
        assert await agent._run_via_engine() == "ok"
        assert all("latest request" in prompt for prompt in engine.prompts)
        assert "new" in agent._seen_msg_ids
    asyncio.run(scenario())


def test_pause_waits_for_inflight_work_before_reporting_paused(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        monkeypatch.setattr(agent, "cleanup_engine_thread", lambda: None)
        started, finish = asyncio.Event(), asyncio.Event()
        async def speech():
            started.set()
            await finish.wait()
            return "done"
        monkeypatch.setattr(agent, "generate_speech", speech)
        await session.start("task")
        await asyncio.wait_for(started.wait(), 2)
        await session.pause()
        assert session.status.value == "pausing"
        finish.set()
        for _ in range(100):
            if session.status.value == "paused": break
            await asyncio.sleep(.01)
        assert session.status.value == "paused"
        assert any(message.content == "done" for message in session.message_bus.messages)
        await session.stop()
    asyncio.run(scenario())


def test_pending_approval_cannot_be_treated_as_completed(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        monkeypatch.setattr(agent, "cleanup_engine_thread", lambda: None)
        async def speech():
            await session._on_approval_required(agent.agent_id, {"task": "write", "tool_call": {"action": "write_file"}})
            return ""
        monkeypatch.setattr(agent, "generate_speech", speech)
        await session.start("task")
        for _ in range(100):
            if session.status.value == "paused": break
            await asyncio.sleep(.01)
        assert session.status.value == "paused"
        assert agent.agent_id in session.pending_approvals
        with pytest.raises(ValueError):
            await session.resume()
        await session.stop()
    asyncio.run(scenario())


def test_invalid_approval_preserves_pending_then_allows_valid_decision(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        session.status = module.SessionStatus.PAUSED
        session.message_bus.subscribe(session._on_message)
        session.pending_approvals[agent.agent_id] = {"task": "write", "tool_call": {"action": "write_file"}}
        with pytest.raises(ValueError):
            await session.resolve_approval(agent.agent_id, "invalid")
        assert agent.agent_id in session.pending_approvals
        async def succeed(_decision): return {"reply": "done"}
        monkeypatch.setattr(agent, "resolve_approval", succeed)
        await session.resolve_approval(agent.agent_id, "approve")
        assert not session.pending_approvals
        assert session.status.value == "paused"
        assert any(message.content == "done" for message in session.message_bus.messages)
    asyncio.run(scenario())


def test_uncertain_approval_outcome_cannot_be_repeated(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        session.status = module.SessionStatus.PAUSED
        agent = next(iter(session.agents.values()))
        session.pending_approvals[agent.agent_id] = {"task": "write", "tool_call": {"action": "write_file"}}
        calls = 0
        async def uncertain(_decision):
            nonlocal calls
            calls += 1
            raise TimeoutError("lost response")
        monkeypatch.setattr(agent, "resolve_approval", uncertain)
        with pytest.raises(ValueError): await session.resolve_approval(agent.agent_id, "approve")
        assert session.pending_approvals[agent.agent_id]["resolution_state"] == "outcome_unknown"
        with pytest.raises(ValueError): await session.resolve_approval(agent.agent_id, "approve")
        assert calls == 1
    asyncio.run(scenario())


def test_inflight_approval_is_unknown_after_restart(tmp_path, monkeypatch):
    import json
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        session.status = module.SessionStatus.PAUSED
        agent = next(iter(session.agents.values()))
        session.pending_approvals[agent.agent_id] = {"resolution_state": "resolving", "decision": "approve"}
        await session._save_snapshot()
        data = json.loads((tmp_path / f"{session.session_id}.json").read_text(encoding="utf-8"))
        restored = CollaborationSession.from_snapshot(data)
        assert restored.pending_approvals[agent.agent_id]["resolution_state"] == "outcome_unknown"
        with pytest.raises(ValueError): await restored.resolve_approval(agent.agent_id, "approve")
    asyncio.run(scenario())


def test_engine_pending_is_exposed_and_decision_reaches_engine(tmp_path, monkeypatch):
    import app.bootstrap as bootstrap
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(bootstrap, "_LOOP", None)
    monkeypatch.setattr(bootstrap, "ensure_agent", lambda: None)
    class Engine:
        tracer = None
        def __init__(self): self.sessions, self.decisions = {}, []
        def set_thread_tool_groups(self, *_args): pass
        def set_thread_no_plan(self, *_args): pass
        async def run(self, thread_id, _message, **_kwargs):
            self.sessions[thread_id] = object()
            return {"pending": True, "task": "write", "tool_call": {"action": "write_file"}}
        async def resume(self, thread_id, decision, **_kwargs):
            self.decisions.append((thread_id, decision))
            return {"reply": "rejected"}
    engine = Engine()
    monkeypatch.setattr(bootstrap, "AGENT", engine)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        await session.start("task")
        for _ in range(100):
            if session.status.value == "paused": break
            await asyncio.sleep(.01)
        assert session.status.value == "paused"
        assert session.pending_approvals[agent.agent_id]["tool_call"]["action"] == "write_file"
        assert agent.speech_count == 0
        await session.resolve_approval(agent.agent_id, "reject")
        assert engine.decisions == [(agent.thread_id, "reject")]
        assert any(message.content == "rejected" for message in session.message_bus.messages)
        await session.stop()
    asyncio.run(scenario())


def test_pending_approval_survives_snapshot_restore_without_exposing_key(tmp_path, monkeypatch):
    import json
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        session.message_bus.subscribe(session._on_message)
        agent = next(iter(session.agents.values()))
        await session._on_approval_required(agent.agent_id, {"tool_call": {"action": "write_file", "args": {"api_" + "key": "secret-value-123456"}}})
        snapshot = json.loads((tmp_path / f"{session.session_id}.json").read_text(encoding="utf-8"))
        restored = CollaborationSession.from_snapshot(snapshot)
        assert restored.status.value == "paused"
        assert "secret-value-123456" not in str(restored.pending_approvals)
        assert agent.agent_id in restored.pending_approvals
        with pytest.raises(ValueError): await restored.resume()
    asyncio.run(scenario())


def test_approval_reloads_engine_checkpoint_before_resuming(monkeypatch):
    import app.bootstrap as bootstrap
    import app.session_io as session_io
    monkeypatch.setattr(bootstrap, "_LOOP", None)
    monkeypatch.setattr(bootstrap, "ensure_agent", lambda: None)
    class Engine:
        tracer = None
        def __init__(self): self.sessions, self.decisions = {}, []
        def set_thread_tool_groups(self, *_args): pass
        def set_thread_no_plan(self, *_args): pass
        async def resume(self, thread_id, decision, **_kwargs):
            assert thread_id in self.sessions
            self.decisions.append(decision)
            return {"reply": "ok"}
    engine = Engine()
    monkeypatch.setattr(bootstrap, "AGENT", engine)
    async def restore(target, thread_id): target.sessions[thread_id] = object()
    monkeypatch.setattr(session_io, "restore_session", restore)
    async def scenario():
        agent = AgentInstance("leader", PRESET_ROLES["leader"], "thread")
        assert (await agent.resolve_approval("reject"))["reply"] == "ok"
        assert engine.decisions == ["reject"]
    asyncio.run(scenario())


def test_approval_http_flow_exposes_pending_and_processes_decision(tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import app.collaboration_v2.api as api
    import app.collaboration_v2.session as module
    from app.http_utils import get_auth_ctx
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(api, "_sessions", {})
    monkeypatch.setattr(api, "_ws_connections", {})
    async def pending(agent):
        await agent.on_approval_required(agent.agent_id, {"task": "write", "tool_call": {"action": "write_file"}})
        return ""
    async def resolved(_agent, _decision): return {"reply": "handled"}
    monkeypatch.setattr(AgentInstance, "_run_via_engine", pending)
    monkeypatch.setattr(AgentInstance, "resolve_approval", resolved)
    monkeypatch.setattr(AgentInstance, "cleanup_engine_thread", lambda _self: None)
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_auth_ctx] = lambda: SimpleNamespace(user_id="local", user_role="admin")
    with TestClient(app) as client:
        created = client.post("/api/collab/v2/sessions", json={"user_request": "task", "roles": ["leader"]}).json()["data"]
        sid = created["session_id"]
        for _ in range(100):
            data = client.get(f"/api/collab/v2/sessions/{sid}").json()["data"]
            if data["status"] == "paused": break
            time.sleep(.01)
        assert data["status"] == "paused"
        agent_id = next(iter(data["pending_approvals"]))
        assert client.post(f"/api/collab/v2/sessions/{sid}/resume").status_code == 409
        response = client.post(f"/api/collab/v2/sessions/{sid}/approval", json={"agent_id": agent_id, "decision": "reject"})
        assert response.status_code == 200
        assert response.json()["data"]["pending_approvals"] == {}
        assert any(item["content"] == "handled" for item in client.get(f"/api/collab/v2/sessions/{sid}/messages").json()["data"]["messages"])
        assert client.post(f"/api/collab/v2/sessions/{sid}/stop").status_code == 200


def test_stop_only_triggers_for_explicit_command(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        monkeypatch.setattr(next(iter(session.agents.values())), "cleanup_engine_thread", lambda: None)
        session.message_bus.subscribe(session._on_message)
        await session.send_user_message("停止打印日志", client_message_id="ordinary")
        assert session.status.value == "running"
        stopped = await session.send_user_message("停止", client_message_id="stop")
        assert session.status.value == "stopped"
        retried = await session.send_user_message("停止", client_message_id="stop")
        assert retried.msg_id == stopped.msg_id
    asyncio.run(scenario())


def test_confirmed_artifact_becomes_invalid_when_changed(tmp_path, monkeypatch):
    import hashlib
    import app.collaboration_v2.session as module
    import app.sandbox as sandbox
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(sandbox, "_workdir", lambda: tmp_path)
    async def scenario():
        path = tmp_path / "result.txt"
        path.write_text("first", encoding="utf-8")
        session = CollaborationSession(roles=["leader"])
        session.task_acceptance = {"status": "user_confirmed", "artifacts": {str(path): hashlib.sha256(path.read_bytes()).hexdigest()}}
        await session.refresh_acceptance()
        assert session.task_acceptance["status"] == "user_confirmed"
        path.write_text("changed", encoding="utf-8")
        await session.refresh_acceptance()
        assert session.task_acceptance["status"] == "invalidated"
    asyncio.run(scenario())


def test_invalidation_retries_when_snapshot_save_fails(tmp_path, monkeypatch):
    import hashlib
    import app.collaboration_v2.session as module
    import app.sandbox as sandbox
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(sandbox, "_workdir", lambda: tmp_path)
    async def scenario():
        path = tmp_path / "result.txt"
        path.write_text("before", encoding="utf-8")
        session = CollaborationSession(roles=["leader"])
        session.task_acceptance = {"status": "user_confirmed", "artifacts": {str(path): hashlib.sha256(path.read_bytes()).hexdigest()}}
        path.write_text("after", encoding="utf-8")
        original = session._save_snapshot
        async def fail(): raise OSError("disk unavailable")
        monkeypatch.setattr(session, "_save_snapshot", fail)
        with pytest.raises(OSError): await session.refresh_acceptance()
        assert session.task_acceptance["status"] == "user_confirmed"
        monkeypatch.setattr(session, "_save_snapshot", original)
        await session.refresh_acceptance()
        assert session.task_acceptance["status"] == "invalidated"
    asyncio.run(scenario())


def test_default_collaboration_allows_more_than_eight_speeches(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        monkeypatch.setattr(agent, "cleanup_engine_thread", lambda: None)
        async def speech():
            agent.speech_count += 1
            return "answer"
        monkeypatch.setattr(agent, "generate_speech", speech)
        await session.start("task")
        for expected in range(1, 11):
            for _ in range(200):
                if sum(message.sender_type == "agent" for message in session.message_bus.messages) >= expected:
                    break
                await asyncio.sleep(.01)
            assert session.status.value == "running"
            assert sum(message.sender_type == "agent" for message in session.message_bus.messages) >= expected
            if expected < 10:
                await session.send_user_message(f"more {expected}", client_message_id=f"msg-{expected}")
        await session.stop()
    asyncio.run(scenario())


def test_explicit_agent_speech_limit_is_applied():
    from app.collaboration_v2.types import SessionConfig
    session = CollaborationSession(roles=["leader"], config=SessionConfig(max_agent_speeches=2))
    assert next(iter(session.agents.values())).max_speeches == 2


def test_transient_snapshot_failure_does_not_ack_without_delivery(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)

    async def scenario():
        session = CollaborationSession(roles=["leader"])
        session.message_bus.subscribe(session._on_message)
        agent = next(iter(session.agents.values()))
        original = session._save_snapshot
        attempts = 0

        async def flaky():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("disk unavailable")
            await original()

        monkeypatch.setattr(session, "_save_snapshot", flaky)
        with pytest.raises(OSError):
            await session.send_user_message("hello", client_message_id="stable")
        message = await session.send_user_message("hello", client_message_id="stable")
        assert session.message_bus.get_message_count() == 1
        assert [m.msg_id for m in agent.memory.short_term_memory].count(message.msg_id) == 1
    asyncio.run(scenario())


def test_retry_after_one_agent_delivery_failure_does_not_duplicate(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)

    async def scenario():
        session = CollaborationSession(roles=["leader", "writer"])
        session.message_bus.subscribe(session._on_message)
        agents = list(session.agents.values())
        original = agents[1].on_message
        attempts = 0

        async def flaky(message):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("delivery failed")
            await original(message)

        monkeypatch.setattr(agents[1], "on_message", flaky)
        with pytest.raises(RuntimeError):
            await session.send_user_message("hello", client_message_id="stable")
        message = await session.send_user_message("hello", client_message_id="stable")
        assert session.message_bus.get_message_count() == 1
        for agent in agents:
            assert [m.msg_id for m in agent.memory.short_term_memory].count(message.msg_id) == 1
    asyncio.run(scenario())


def test_session_does_not_finish_while_user_message_is_being_saved(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        monkeypatch.setattr(agent, "cleanup_engine_thread", lambda: None)
        started, finish, saving, release = (asyncio.Event() for _ in range(4))
        calls = 0
        async def speech():
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set(); await finish.wait(); return ""
            return "processed"
        monkeypatch.setattr(agent, "generate_speech", speech)
        await session.start("task")
        await asyncio.wait_for(started.wait(), 2)
        original = session._save_snapshot
        async def delayed():
            if not saving.is_set():
                saving.set(); await release.wait()
            await original()
        monkeypatch.setattr(session, "_save_snapshot", delayed)
        sending = asyncio.create_task(session.send_user_message("new instruction", client_message_id="race"))
        await asyncio.wait_for(saving.wait(), 2)
        finish.set(); await asyncio.sleep(.15)
        assert session.status.value == "running"
        release.set(); await sending
        for _ in range(100):
            if any(m.content == "processed" for m in session.message_bus.messages): break
            await asyncio.sleep(.01)
        assert any(m.content == "processed" for m in session.message_bus.messages)
        await session.stop()
    asyncio.run(scenario())
