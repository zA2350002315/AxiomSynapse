import asyncio

from app.collaboration_v2.agent import AgentInstance
from app.collaboration_v2.types import PRESET_ROLES
from app.collaboration_v2.session import CollaborationSession


def test_tool_trace_is_forwarded_once_for_the_matching_agent():
    async def scenario():
        agent = AgentInstance("agent-a", PRESET_ROLES["leader"], "session")
        seen = set()
        forwarded = []
        async def on_end(agent_id, name, result, success, _call_id):
            forwarded.append((agent_id, name, result, success))
        agent.on_tool_call_end = on_end
        records = [
            {"thread_id": "other", "tool": {"name": "wrong", "ok": True}},
            {"thread_id": agent.thread_id, "tool": {"name": "read_file", "ok": False, "error": "missing"}},
        ]
        await agent._forward_tool_trace(records, seen)
        await agent._forward_tool_trace(records, seen)
        assert forwarded == [("agent-a", "read_file", "missing", False)]
    asyncio.run(scenario())


def test_parallel_tool_trace_forwards_each_call_and_result():
    async def scenario():
        agent = AgentInstance("agent-a", PRESET_ROLES["leader"], "session")
        events = []
        async def start(_agent, name, args, _call_id):
            events.append(("start", name, args))
        async def end(_agent, name, result, success, _call_id):
            events.append(("end", name, result, success))
        agent.on_tool_call_start, agent.on_tool_call_end = start, end
        await agent._forward_tool_trace([{"thread_id": agent.thread_id, "tool": {"calls": [
            {"name": "read_file", "args": {"path": "a"}, "ok": True, "result_preview": "contents"},
            {"name": "search", "args": {}, "ok": False, "error": "failed"},
        ]}}], set())
        assert events == [("start", "read_file", {"path": "a"}), ("end", "read_file", "contents", True),
                          ("start", "search", {}), ("end", "search", "failed", False)]
    asyncio.run(scenario())


def test_tool_events_share_unique_call_ids_for_parallel_calls(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        session.message_bus.subscribe(session._on_message)
        broadcast = []
        async def start(_agent, _name, _args, call_id):
            broadcast.append(call_id)
        async def end(_agent, _name, _result, _success, call_id):
            broadcast.append(call_id)
        session.on_tool_call_start, session.on_tool_call_end = start, end
        await agent._forward_tool_trace([{"thread_id": agent.thread_id, "tool": {"calls": [
            {"name": "read", "ok": True}, {"name": "read", "ok": True}
        ]}}], set())
        messages = session.get_messages()
        ids = [m["metadata"]["tool_call" if m["msg_type"] == "tool_call" else "tool_result"]["tool_call_id"] for m in messages]
        assert ids[0] == ids[1] and ids[2] == ids[3] and ids[0] != ids[2]
        assert broadcast == ids
    asyncio.run(scenario())


def test_text_only_task_can_be_manually_accepted(tmp_path, monkeypatch):
    import app.collaboration_v2.api as api
    import app.collaboration_v2.session as module
    from types import SimpleNamespace
    from fastapi import HTTPException
    import pytest
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        session.owner_id = "local"
        session.status = module.SessionStatus.COMPLETED
        monkeypatch.setattr(api, "_sessions", {session.session_id: session})
        human = await session.message_bus.publish(content="我的问题", sender_type="human", sender_name="用户")
        with pytest.raises(HTTPException):
            await api.accept_session(session.session_id, api.AcceptSessionRequest(message_id=human.msg_id), SimpleNamespace(user_role="admin", user_id="local"))
        with pytest.raises(HTTPException):
            await api.accept_session(session.session_id, api.AcceptSessionRequest(message_id="missing"), SimpleNamespace(user_role="admin", user_id="local"))
        failure = await session.message_bus.publish(content="[出错] 模型连接失败", sender_type="agent", sender_name="Leader")
        with pytest.raises(HTTPException):
            await api.accept_session(session.session_id, api.AcceptSessionRequest(message_id=failure.msg_id), SimpleNamespace(user_role="admin", user_id="local"))
        message = await session.message_bus.publish(content="结果：144", sender_type="agent", sender_name="Leader")
        result = await api.accept_session(session.session_id, api.AcceptSessionRequest(message_id=message.msg_id), SimpleNamespace(user_role="admin", user_id="local"))
        assert result["data"]["task_acceptance"]["message_id"] == message.msg_id
    asyncio.run(scenario())


def test_agent_receives_actual_workspace_path(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    agent = AgentInstance("agent-a", PRESET_ROLES["writer"], "session")
    assert str(tmp_path) in agent._build_engine_user_message()


def test_tool_result_is_visible_but_not_sent_to_agent_memory(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        agent = next(iter(session.agents.values()))
        session.message_bus.subscribe(session._on_message)
        await session._on_tool_call_end(agent.agent_id, "read_file", "missing", False)
        message = session.get_messages()[0]
        assert message["msg_type"] == "tool_result"
        assert message["metadata"]["tool_result"]["tool_name"] == "read_file"
        assert message["metadata"]["tool_result"]["success"] is False
        assert not agent.memory.get_short_term_memory()
    asyncio.run(scenario())


def test_retrying_same_client_message_does_not_publish_twice(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        first, second = await asyncio.gather(
            session.send_user_message("hello", client_message_id="retry-id"),
            session.send_user_message("hello", client_message_id="retry-id"),
        )
        assert first.msg_id == second.msg_id
        assert session.message_bus.get_message_count() == 1
    asyncio.run(scenario())


def test_failed_snapshot_does_not_acknowledge_message(monkeypatch):
    import pytest
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        async def fail():
            raise OSError("disk unavailable")
        monkeypatch.setattr(session, "_save_snapshot", fail)
        with pytest.raises(OSError):
            await session.send_user_message("hello", client_message_id="retry-id")
    asyncio.run(scenario())


def test_message_sent_while_paused_is_queued_for_resume(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        session.status = module.SessionStatus.PAUSED
        session.message_bus.subscribe(session._on_message)
        await session.send_user_message("请继续处理")
        assert session.speech_scheduler.get_waiting_count() == 1
    asyncio.run(scenario())


def test_agent_claiming_final_conclusion_does_not_end_session(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader", "researcher"])
        agent, researcher = session.agents.values()
        started, release, final = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def speech():
            await started.wait()
            return "最终结论：还有产物需要检查。"
        async def research():
            started.set()
            await release.wait()
            return ""
        async def on_message(message):
            if message.sender_id == agent.agent_id: final.set()
        agent.generate_speech = speech
        researcher.generate_speech = research
        session.message_bus.subscribe(on_message)
        await session.start("生成报告")
        await session.speech_scheduler.request_speech(researcher.agent_id, 10)
        try:
            await asyncio.wait_for(final.wait(), 2)
            assert session.status.value == "running"
            assert session.get_status()["task_acceptance"]["status"] == "not_configured"
            release.set()
            await asyncio.wait_for(asyncio.shield(session._speech_task), 2)
            assert session.status.value == "completed"
            assert session.get_status()["task_acceptance"]["status"] == "not_configured"
        finally:
            if session.status.value != "completed": await session.stop()
    asyncio.run(scenario())


def test_running_session_snapshot_restores_paused_with_messages(tmp_path, monkeypatch):
    import json
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        session.owner_id = "owner"
        session.message_bus.subscribe(session._on_message)
        await session.send_user_message("hello", client_message_id="stable-id")
        snapshot = json.loads((tmp_path / f"{session.session_id}.json").read_text(encoding="utf-8"))
        restored = CollaborationSession.from_snapshot(snapshot)
        assert restored.status.value == "paused"
        assert restored.owner_id == "owner"
        assert restored.get_messages()[0]["content"] == "hello"
        same = await restored.send_user_message("hello", client_message_id="stable-id")
        assert same.msg_id == session.get_messages()[0]["msg_id"]
        assert restored.message_bus.get_message_count() == 1
        await restored.send_user_message("second")
        saved_again = json.loads((tmp_path / f"{session.session_id}.json").read_text(encoding="utf-8"))
        assert [message["content"] for message in saved_again["messages"]] == ["hello", "second"]
    asyncio.run(scenario())


def test_recovery_snapshot_survives_a_new_process(tmp_path):
    import os
    import subprocess
    import sys
    env = {**os.environ, "SA_APP_DIR": str(tmp_path), "PYTHONIOENCODING": "utf-8"}
    create = """
import asyncio
from app.collaboration_v2.session import CollaborationSession
async def main():
    s = CollaborationSession(roles=['leader'])
    s.message_bus.subscribe(s._on_message)
    await s.send_user_message('before-restart', client_message_id='stable')
    print(s.session_id)
asyncio.run(main())
"""
    first = subprocess.run([sys.executable, "-c", create], env=env, text=True, capture_output=True, check=True)
    session_id = first.stdout.strip().splitlines()[-1]
    restore = """
import asyncio, json, sys
from pathlib import Path
from app.app_paths import WRITABLE_DIR
from app.collaboration_v2.session import CollaborationSession
async def main():
    data = json.loads((WRITABLE_DIR / 'data' / 'collab_v2' / (sys.argv[1] + '.json')).read_text(encoding='utf-8'))
    s = CollaborationSession.from_snapshot(data)
    assert s.status.value == 'paused'
    assert s._speech_task is None
    await s.send_user_message('before-restart', client_message_id='stable')
    assert s.message_bus.get_message_count() == 1
asyncio.run(main())
"""
    subprocess.run([sys.executable, "-c", restore, session_id], env=env, text=True, capture_output=True, check=True)


def test_restore_enforces_owner_and_does_not_replace_live_session(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import pytest
    from fastapi import HTTPException
    import app.collaboration_v2.session as session_module
    import app.collaboration_v2.api as api
    monkeypatch.setattr(session_module, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(api, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(api, "_sessions", {})
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        session.owner_id = "alice"
        session._save_to_history()
        with pytest.raises(HTTPException) as denied:
            await api.restore_history(session.session_id, SimpleNamespace(user_role="restricted", user_id="bob"))
        assert denied.value.status_code == 403
        result = await api.restore_history(session.session_id, SimpleNamespace(user_role="restricted", user_id="alice"))
        assert result["data"]["status"] == "paused"
        with pytest.raises(HTTPException) as duplicate:
            await api.restore_history(session.session_id, SimpleNamespace(user_role="restricted", user_id="alice"))
        assert duplicate.value.status_code == 409
    asyncio.run(scenario())


def test_completed_history_opens_after_restart_without_restarting_or_changing_record(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    import pytest
    from fastapi import HTTPException
    import app.collaboration_v2.session as session_module
    import app.collaboration_v2.api as api
    monkeypatch.setattr(session_module, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(api, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(api, "_sessions", {})
    async def scenario():
        session = CollaborationSession(roles=["leader"])
        session.owner_id = "alice"
        session.message_bus.subscribe(session._on_message)
        await session.send_user_message("已保存的讨论")
        session.status = session_module.SessionStatus.COMPLETED
        session.completed_at = 12345.0
        session.task_acceptance = {"status":"user_confirmed", "artifacts":{}, "message_id":"m1"}
        session._save_to_history()
        path = tmp_path / f"{session.session_id}.json"
        original = path.read_bytes()
        with pytest.raises(HTTPException) as denied:
            await api.restore_history(session.session_id, SimpleNamespace(user_role="restricted", user_id="bob"))
        assert denied.value.status_code == 403
        result = await api.restore_history(session.session_id, SimpleNamespace(user_role="restricted", user_id="alice"))
        restored = api._sessions[session.session_id]
        assert result["data"]["status"] == "completed"
        assert result["data"]["completed_at"] == 12345.0
        assert result["data"]["task_acceptance"]["status"] == "user_confirmed"
        assert restored.get_messages()[0]["content"] == "已保存的讨论"
        assert restored._speech_task is None and not restored._restored
        assert path.read_bytes() == original
    asyncio.run(scenario())


def test_acceptance_rechecks_actual_artifact_before_user_confirmation(tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace
    import pytest
    from fastapi import HTTPException
    import app.collaboration_v2.api as api
    import app.collaboration_v2.session as module
    import app.sandbox as sandbox
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(sandbox, "_workdir", lambda: tmp_path)
    session = CollaborationSession(roles=["leader"])
    session.owner_id = "local"
    session.status = module.SessionStatus.COMPLETED
    path = tmp_path / "report.txt"
    path.write_text("first", encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    async def artifacts(_session):
        return [{"path": str(path), "sha256": digest}]
    monkeypatch.setattr(api, "_session_artifacts", artifacts)
    monkeypatch.setattr(api, "_sessions", {session.session_id: session})
    async def scenario():
        ctx = SimpleNamespace(user_role="admin", user_id="local")
        path.write_text("changed", encoding="utf-8")
        with pytest.raises(HTTPException):
            await api.accept_session(session.session_id, api.AcceptSessionRequest(artifacts={str(path): digest}), ctx)
        assert session.get_status()["task_acceptance"]["status"] == "not_configured"
        path.write_text("first", encoding="utf-8")
        result = await api.accept_session(session.session_id, api.AcceptSessionRequest(artifacts={str(path): digest}), ctx)
        assert result["data"]["task_acceptance"]["status"] == "user_confirmed"
    asyncio.run(scenario())
