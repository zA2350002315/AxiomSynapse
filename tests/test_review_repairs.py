import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("index_state", ["missing", "empty"])
def test_missing_history_index_rebuilds_existing_shards(tmp_path, monkeypatch, index_state):
    import app.memory.chat_history as history
    monkeypatch.setattr(history, "HISTORY_FILE", tmp_path / "legacy.json")
    monkeypatch.setattr(history, "INDEX_FILE", tmp_path / "index.json")
    monkeypatch.setattr(history, "SHARDS_DIR", tmp_path / "threads")
    monkeypatch.setattr(history, "_migrated", False)
    history.save_thread("saved", "title", 1, [{"role": "user", "content": "keep me"}])
    history.INDEX_FILE.unlink()
    if index_state == "empty":
        history.INDEX_FILE.write_text('{"version": 2, "threads": {}}', encoding="utf-8")
    history._migrated = False
    assert history.list_threads()["saved"]["messages"][0]["content"] == "keep me"


def test_collaboration_keeps_archived_messages_across_restart(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)

    async def scenario():
        session = module.CollaborationSession("archive-test", roles=["leader"])
        limit = session.message_bus.MAX_MESSAGES
        for i in range(limit + 1):
            await session.message_bus.publish(str(i), "human", notify=False)
        await session._save_snapshot()
        assert len(session.message_bus.messages) <= limit
        saved = json.loads((tmp_path / "archive-test.json").read_text(encoding="utf-8"))
        assert len(saved["messages"]) == limit + 1
        restored = module.CollaborationSession.from_snapshot(saved)
        assert restored.message_bus.get_message_count() == limit + 1
        assert len(restored.message_bus.messages) <= limit
        await restored.message_bus.publish("after restart", "human", notify=False)
        await restored._save_snapshot()
        assert restored.get_messages(limit=1)[0]["content"] == "0"
        assert restored.get_messages(limit=1, offset=limit + 1)[0]["content"] == "after restart"
        assert len(restored.get_messages(limit=limit + 2)) == limit + 2
    asyncio.run(scenario())


def test_failed_collaboration_save_keeps_unsaved_messages(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)

    async def scenario():
        session = module.CollaborationSession("save-failure", roles=["leader"])
        for i in range(session.message_bus.MAX_MESSAGES + 1):
            await session.message_bus.publish(str(i), "human", notify=False)
        with monkeypatch.context() as patch:
            patch.setattr(module.os, "replace", Mock(side_effect=OSError("disk full")))
            with pytest.raises(OSError):
                await session._save_snapshot()
        await session._save_snapshot()
        saved = json.loads((tmp_path / "save-failure.json").read_text(encoding="utf-8"))
        assert saved["messages"][0]["content"] == "0"
        assert len(saved["messages"]) == session.message_bus.MAX_MESSAGES + 1
    asyncio.run(scenario())


def test_cancelled_snapshot_waits_for_disk_before_next_save(tmp_path, monkeypatch):
    import threading
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)

    async def scenario():
        session = module.CollaborationSession("cancel-save", roles=["leader"])
        await session.message_bus.publish("first", "human", notify=False)
        started, release = threading.Event(), threading.Event()
        original = session._save_to_history
        calls = []
        def slow_save():
            calls.append(1)
            if len(calls) == 1:
                started.set()
                assert release.wait(5)
            return original()
        monkeypatch.setattr(session, "_save_to_history", slow_save)
        first = asyncio.create_task(session._save_snapshot())
        assert await asyncio.to_thread(started.wait, 5)
        first.cancel()
        await session.message_bus.publish("second", "human", notify=False)
        second = asyncio.create_task(session._save_snapshot())
        try:
            await asyncio.sleep(.02)
            assert len(calls) == 1
        finally:
            release.set()
            await asyncio.gather(first, second, return_exceptions=True)
        assert [m["content"] for m in session.get_messages()] == ["first", "second"]
    asyncio.run(scenario())


def test_archived_collaboration_messages_reach_http_websocket_and_acceptance(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from unittest.mock import AsyncMock
    from app.collaboration_v2 import api
    import app.collaboration_v2.session as module
    from app.collaboration_v2.message_bus import MessageBus
    from app.collaboration_v2.types import SessionStatus
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(api, "_COLLAB_HISTORY_DIR", tmp_path)
    monkeypatch.setattr(MessageBus, "MAX_MESSAGES", 3)
    session = module.CollaborationSession("api-archive", roles=["leader"])
    async def prepare():
        for i in range(4):
            await session.message_bus.publish(str(i), "agent", notify=False)
        session.status = SessionStatus.COMPLETED
        await session._save_snapshot()
    asyncio.run(prepare())
    first = session.get_messages(limit=1)[0]
    assert session.message_bus.get_message_by_id(first["msg_id"]) is None
    monkeypatch.setattr(api, "_sessions", {session.session_id: session})
    monkeypatch.setattr(api, "_ws_connections", {})
    monkeypatch.setattr(api, "authenticate_websocket", AsyncMock())
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_auth_ctx] = lambda: SimpleNamespace(user_id="local", user_role="admin")
    base = "/api/collab/v2"
    with TestClient(app) as client:
        page = client.get(f"{base}/sessions/{session.session_id}/messages?limit=1&offset=0").json()["data"]
        assert page["total"] == 4 and page["messages"] == [first]
        with client.websocket_connect(f"{base}/ws?session_id={session.session_id}") as websocket:
            assert websocket.receive_json()["type"] == "connected"
            assert websocket.receive_json()["type"] == "session_state"
            history = websocket.receive_json()
            assert history["type"] == "message_history"
            assert [m["content"] for m in history["data"]["messages"]] == ["0", "1", "2", "3"]
        accepted = client.post(f"{base}/sessions/{session.session_id}/acceptance", json={"message_id": first["msg_id"]})
        assert accepted.status_code == 200
        assert accepted.json()["data"]["task_acceptance"]["status"] == "user_confirmed"


def test_launcher_never_kills_unrelated_port_owner(monkeypatch):
    import launcher
    run = Mock(return_value=SimpleNamespace(stdout="TCP  127.0.0.1:8765  0.0.0.0:0  LISTENING  12345\n"))
    monkeypatch.setattr(launcher.subprocess, "run", run)
    monkeypatch.setattr(launcher, "_is_project_process", lambda pid: False, raising=False)
    monkeypatch.setattr(launcher.time, "sleep", lambda _: None)
    launcher._kill_by_port()
    assert not any(call.args[0][0] == "taskkill" for call in run.call_args_list)


def test_launcher_rejects_reused_pid_file(tmp_path, monkeypatch):
    import launcher
    pid_file = tmp_path / "server.pid"
    pid_file.write_text("12345")
    monkeypatch.setattr(launcher, "PID_FILE", pid_file)
    monkeypatch.setattr(launcher, "_is_running", lambda pid: True)
    monkeypatch.setattr(launcher, "_is_project_process", lambda pid: False, raising=False)
    kill = Mock()
    monkeypatch.setattr(launcher.os, "kill", kill)
    monkeypatch.setattr(launcher.subprocess, "run", Mock(return_value=SimpleNamespace(stdout="")))
    monkeypatch.setattr(launcher.time, "sleep", lambda _: None)
    assert launcher.cmd_stop() == 1
    kill.assert_not_called()


def test_launcher_recognizes_venv_child_and_rejects_other_scripts(monkeypatch):
    import launcher
    parent = {"ExecutablePath": str(launcher.ROOT / ".venv" / "Scripts" / "python.exe"),
              "CommandLine": 'python.exe start_with_integrations.py', "ParentProcessId": 1}
    child = {"ExecutablePath": str(launcher.ROOT / "base" / "python.exe"),
             "CommandLine": 'python.exe start_with_integrations.py', "ParentProcessId": 2}
    monkeypatch.setattr(launcher, "_process_info", lambda pid: {2: parent, 3: child}.get(pid))
    assert launcher._is_project_process(2)
    assert launcher._is_project_process(3)
    parent["CommandLine"] = 'python.exe -m app.fastapi_server'
    assert launcher._is_project_process(2)
    parent["CommandLine"] = 'python.exe unrelated.py'
    assert not launcher._is_project_process(2)
    assert not launcher._is_project_process(3)
    assert not launcher._is_project_process(99)


def test_restart_does_not_start_after_refused_stop(monkeypatch):
    import launcher
    monkeypatch.setattr(launcher, "cmd_stop", lambda: 1)
    start = Mock()
    monkeypatch.setattr(launcher, "cmd_start", start)
    assert launcher.cmd_restart() == 1
    start.assert_not_called()


@pytest.mark.parametrize("operation", ["recover", "discard"])
def test_recovery_rejects_other_users(operation):
    from app.api import session_recovery as api
    from app.memory import session_checkpoint as sc
    from app.security.context import execution_owner
    token = execution_owner.set("alice")
    try:
        sc.save_checkpoint("private", SimpleNamespace(messages=[]), status=sc.SessionStatus.INTERRUPTED)
    finally:
        execution_owner.reset(token)
    ctx = SimpleNamespace(user_id="bob", user_role="restricted", running={})
    response = asyncio.run(getattr(api, "handle_" + operation + "_session")(None, "private", ctx))
    assert response.status_code == 403
    assert sc.get_store().get("private").status == sc.SessionStatus.INTERRUPTED


def test_recovery_filters_owners_and_preserves_identity():
    from app.api import session_recovery as api
    from app.memory import session_checkpoint as sc
    from app.security.context import execution_owner
    state = SimpleNamespace(messages=[])
    token = execution_owner.set("alice")
    try:
        sc.mark_running("private", state)
        sc.get_store().mark_pending_effects("effect-only")
    finally:
        execution_owner.reset(token)
    sc.mark_completed("private", state)
    sc.mark_interrupted("private", state)
    sc.mark_interrupted("effect-only", state)
    sc.get_store().upsert(sc.SessionCheckpoint("legacy", status="interrupted"))
    assert sc.get_store().get("private").metadata["owner_id"] == "alice"
    assert sc.get_store().get("effect-only").metadata["owner_id"] == "alice"
    for user, expected in [("alice", {"private", "effect-only"}), ("bob", set())]:
        ctx = SimpleNamespace(user_id=user, user_role="restricted", running={})
        response = asyncio.run(api.handle_list_interrupted(None, ctx))
        rows = json.loads(response.body)["data"]["sessions"]
        assert {row["thread_id"] for row in rows} == expected
    ctx = SimpleNamespace(user_id="alice", user_role="restricted", running={})
    assert asyncio.run(api.handle_recover_session(None, "private", ctx)).status_code == 200


def test_legacy_recovery_is_admin_only():
    from app.api import session_recovery as api
    from app.memory import session_checkpoint as sc
    store = sc.get_store()
    store.upsert(sc.SessionCheckpoint("legacy", status="interrupted"))
    with store._get_conn() as connection:
        connection.execute("UPDATE session_checkpoints SET metadata='{}' WHERE thread_id='legacy'")
    ctx = SimpleNamespace(user_id="bob", user_role="restricted", running={})
    assert asyncio.run(api.handle_recover_session(None, "legacy", ctx)).status_code == 403
    ctx = SimpleNamespace(user_id="local", user_role="admin", running={})
    assert asyncio.run(api.handle_recover_session(None, "legacy", ctx)).status_code == 200


@pytest.mark.parametrize("case", ["missing_key", "unsupported", "missing_dependency", "service_failure"])
def test_search_failures_are_tool_failures(monkeypatch, case):
    from app.tools_extra.web_tools import register_web_tools
    from synapse_agent.tools import ToolRegistry
    registry = ToolRegistry()
    register_web_tools(registry)
    name, args = "search_web", {"query": "test"}
    if case == "missing_key":
        monkeypatch.setattr("app.config.models.get_service_key", lambda _: "")
        name = "tavily_search"
    elif case == "unsupported":
        args["search_engine"] = "unsupported"
    elif case == "missing_dependency":
        monkeypatch.setitem(sys.modules, "ddgs", None)
    else:
        monkeypatch.setitem(sys.modules, "ddgs", SimpleNamespace(DDGS=Mock(side_effect=ConnectionError("offline"))))
    result = asyncio.run(registry.acall_with(name, args))
    assert result.ok is False
    assert json.loads(result.error)["error_code"]


def test_successful_search_keeps_result_list(monkeypatch):
    from app.tools_extra.web_tools import register_web_tools
    from synapse_agent.tools import ToolRegistry
    from unittest.mock import MagicMock
    client = MagicMock()
    client.__enter__.return_value.text.return_value = [{"title": "source", "href": "https://example.com", "body": "answer"}]
    monkeypatch.setitem(sys.modules, "ddgs", SimpleNamespace(DDGS=lambda: client))
    registry = ToolRegistry()
    register_web_tools(registry)
    result = asyncio.run(registry.acall_with("search_web", {"query": "test"}))
    assert result.ok and result.result[0]["title"] == "source"
    client.__enter__.return_value.text.assert_called_once_with(
        "test", max_results=5, backend="bing")
    assert registry.get("search_web").parameters["properties"]["search_engine"]["default"] == "bing"
