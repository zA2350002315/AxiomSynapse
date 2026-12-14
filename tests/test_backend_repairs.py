"""Offline regressions for the backend audit repairs; all writes use tmp_path."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request


def request(host="203.0.113.1", token=""):
    headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
    return Request({"type": "http", "client": (host, 1), "headers": headers,
                    "method": "GET", "path": "/api/test", "query_string": b""})


def test_remote_auth_denies_missing_and_invalid_credentials(monkeypatch):
    import app.bootstrap as bootstrap
    from app.infra.http_utils import get_auth_ctx
    monkeypatch.setattr(bootstrap, "get_context", lambda: SimpleNamespace(
        host="0.0.0.0", self_ips={"203.0.113.1"}, a2a_token=""))
    for token in ("", "invalid"):
        with pytest.raises(HTTPException) as error:
            asyncio.run(get_auth_ctx(request(token=token)))
        assert error.value.status_code == 401


def test_auth_context_is_per_request(monkeypatch):
    import app.bootstrap as bootstrap
    import app.security.api_keys as keys
    from app.infra.http_utils import get_auth_ctx
    shared = SimpleNamespace(host="127.0.0.1", self_ips=set(), a2a_token="")
    key = SimpleNamespace(role="restricted", key_id="k1", user_id="u1",
                          check_rate_limit=lambda: True, increment_usage=lambda: None)
    monkeypatch.setattr(bootstrap, "get_context", lambda: shared)
    monkeypatch.setattr(keys, "get_api_key_manager", lambda: SimpleNamespace(validate_key=lambda t: key, _lock=__import__("threading").RLock()))
    restricted = asyncio.run(get_auth_ctx(request(token="sk-test")))
    local = asyncio.run(get_auth_ctx(request("127.0.0.1")))
    assert restricted is not local and restricted is not shared
    assert restricted.api_key is key and local.api_key is None
    assert restricted.user_role == "restricted" and local.user_role == "admin"
    assert not hasattr(shared, "api_key")


def test_key_update_and_rotation_survive_restart(tmp_path, monkeypatch):
    from app.security.api_keys import APIKeyManager
    monkeypatch.chdir(tmp_path)
    manager = APIKeyManager()
    old_id, old_secret = manager.generate_key("test", "u", role="admin", expires_in_days=1)
    manager.update_key(old_id, name="updated", rate_limit=23)
    assert APIKeyManager().get_key(old_id).name == "updated"
    expiry = manager.get_key(old_id).expires_at
    new_id, new_secret = manager.rotate_key(old_id)
    reloaded = APIKeyManager()
    assert reloaded.validate_key(old_secret) is None
    assert reloaded.validate_key(new_secret).role == "admin"
    assert reloaded.get_key(new_id).expires_at == expiry


def test_git_arguments_are_not_shell_code(monkeypatch, tmp_path):
    import subprocess
    from app.tools_extra.git_tools import git_status, git_commit, git_diff
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    path = str(tmp_path / "repo & echo injected")
    git_status(path)
    git_commit(path, 'message " & echo injected', ["-file & x"])
    git_diff(path, "-file & x")
    assert all(isinstance(args, list) and not kw.get("shell") and kw.get("cwd") == path
               for args, kw in calls)
    assert calls[1][0][-2:] == ["--", "-file & x"]
    assert calls[2][0][-1] == 'message " & echo injected'
    assert calls[3][0][-2:] == ["--", "-file & x"]


@pytest.mark.parametrize("name", [".", "..", "a/b", "a\\b"])
def test_plugin_rejects_unsafe_name(name):
    from app.plugins.manifest import PluginManifest
    assert PluginManifest(name=name, version="1", entry_point="plugin").validate()


def test_artifact_paths_cannot_escape(tmp_path, monkeypatch):
    from app.services import artifacts
    monkeypatch.setattr(artifacts, "ARTIFACTS_ROOT", tmp_path / "artifacts")
    source = tmp_path / "source.txt"
    source.write_text("safe")
    assert artifacts.stage_code_text("bad", "../../escape", "py", "x", 1) is None
    assert artifacts.stage_deliverable(source, "../../escape") is None
    assert artifacts.stage_deliverable(source, "t", kind="../escape") is None


def test_promoted_state_fields_reset_and_update():
    from synapse_agent import SynapseState
    from app.services.state_schema import sp
    state = SynapseState(thread_id="t", total_tokens=12, tools_used=["old"])
    assert sp.get(state, "total_tokens") == 12
    assert sp.pop(state, "total_tokens") == 12
    assert state.total_tokens == 0
    sp.pop(state, "tools_used")
    sp.append(state, "tools_used", "new")
    assert state.tools_used == ["new"]
    sp.set(state, "done", True)
    assert state.done


def test_strict_batch_and_deferred_tools_require_approval():
    from app.graph_runtime.nodes.routing import route_llm, route_tool
    from app.services.state_schema import sp
    from synapse_agent import SynapseState
    ctx = SimpleNamespace(hitl_mode="strict", sensitive=set(), graph_spec={})
    deps = {"TOOL_CALL_KEY": "tool_call", "FORCE_APPROVE": set(),
            "_program_route_or": lambda *a: None,
            "_approval_target": lambda *a: "approval_node", "LAST_TOOL_CALL_KEY": "last_tool_call"}
    state = SynapseState(thread_id="t", tool_calls=[
        {"id": "1", "action": "read_file", "args": {}},
        {"id": "2", "action": "read_file", "args": {}}])
    assert asyncio.run(route_llm(state, ctx, deps)) == "approval_node"
    sp.pop(state, "tool_call", None)
    assert asyncio.run(route_tool(state, ctx, deps)) == "approval_node"


def test_model_save_does_not_encrypt_callers_data(tmp_path, monkeypatch):
    import app.config.models as models
    monkeypatch.setattr(models, "MODELS_FILE", tmp_path / "models.json")
    monkeypatch.setattr(models, "notify_config_change", lambda *a: None)
    data = {"providers": {"p": {"api_key": "test-secret"}}, "models": []}
    models.save_models(data)
    assert data["providers"]["p"]["api_key"] == "test-secret"
    first = models.load_models()
    first["providers"].clear()
    assert models.load_models()["providers"]["p"]["api_key"] == "test-secret"


def test_durable_cancel_reaches_running_coroutine(tmp_path):
    from app.durable_execution.executor import TaskExecutor
    from app.durable_execution.task_manager import TaskManager
    from app.durable_execution.models import TaskStatus
    async def scenario():
        manager = TaskManager(str(tmp_path / "tasks.db"))
        executor = TaskExecutor(manager)
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def handler(task, checkpoint):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        executor.set_exec_handler(handler)
        task = await executor.submit_task("test", {})
        await asyncio.wait_for(started.wait(), 1)
        assert executor.cancel_task(task.task_id)
        await asyncio.wait_for(cancelled.wait(), 1)
        assert manager.get_task(task.task_id).status == TaskStatus.CANCELLED
    asyncio.run(scenario())


def test_durable_resume_supplies_checkpoint(tmp_path):
    from app.durable_execution.executor import TaskExecutor
    from app.durable_execution.task_manager import TaskManager
    from app.durable_execution.models import TaskStatus
    async def scenario():
        manager = TaskManager(str(tmp_path / "tasks.db"))
        executor = TaskExecutor(manager)
        task = manager.create_task("test", {})
        manager.start_task(task.task_id)
        manager.pause_task(task.task_id)
        manager.save_checkpoint(task.task_id, thread_id="t", state={"completed": 1}, node_name="second", step=1)
        seen = []
        async def handler(task, checkpoint):
            seen.append(checkpoint.state)
            return {"reply": "done"}
        executor.set_exec_handler(handler)
        await executor.resume_task(task.task_id)
        await asyncio.wait_for(asyncio.gather(*list(executor._running_tasks.values())), 2)
        assert seen == [{"completed": 1}]
        assert manager.get_task(task.task_id).status == TaskStatus.COMPLETED
    asyncio.run(scenario())


def test_collab_completion_can_be_called_from_speech_task(tmp_path, monkeypatch):
    import app.collaboration_v2.session as module
    monkeypatch.setattr(module, "_COLLAB_HISTORY_DIR", tmp_path)
    async def scenario():
        session = module.CollaborationSession(roles=[])
        session._speech_task = asyncio.current_task()
        await session._complete()
        assert session.status.value == "completed"
    asyncio.run(scenario())


def test_legacy_memory_is_preserved(tmp_path):
    import sqlite3
    from app.memory.store import MemoryStore
    path = tmp_path / "memory.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE memories (id INTEGER, content TEXT)")
        db.execute("INSERT INTO memories VALUES (1, 'old fact')")
    MemoryStore(path)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT content FROM memories").fetchone()[0] == "old fact"


def test_sqlite_migration_keeps_committed_wal_data(tmp_path, monkeypatch):
    import sqlite3
    from app.infra import storage
    source, target = tmp_path / "old.db", tmp_path / "data" / "new.db"
    db = sqlite3.connect(source)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE t (value TEXT)")
    db.execute("INSERT INTO t VALUES ('latest')")
    db.commit()
    monkeypatch.setattr(storage, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(storage, "_LEGACY", {"old.db": "memory"})
    monkeypatch.setattr(storage, "db_path", lambda name: target)
    monkeypatch.delenv("SA_MEMORY_PATH", raising=False)
    try:
        assert storage.migrate_legacy_dbs()
        with sqlite3.connect(target) as restored:
            assert restored.execute("SELECT value FROM t").fetchone()[0] == "latest"
    finally:
        db.close()


@pytest.mark.parametrize("size,overlap", [(0, 0), (-1, 0), (4, 4), (4, 5), (4, -1)])
def test_chunker_rejects_non_progressing_input(size, overlap):
    from app.rag.chunker import FixedLengthChunker
    with pytest.raises(ValueError):
        FixedLengthChunker(chunk_size=size, overlap=overlap)


def test_transcript_fts_rows_use_base_ids_after_duplicate_insert(tmp_path):
    from app.memory.transcript_store import TranscriptStore
    store = TranscriptStore(str(tmp_path / "transcripts.db"))
    store.log_messages("t", [{"role": "user", "content": "first entry"}])
    store.log_messages("t", [{"role": "user", "content": "first entry"},
                             {"role": "assistant", "content": "second entry"}])
    with store._conn() as db:
        assert db.execute("SELECT id FROM transcripts ORDER BY id").fetchall() == db.execute(
            "SELECT rowid FROM transcripts_fts ORDER BY rowid").fetchall()


def test_admin_dependency_rejects_restricted(monkeypatch):
    from app.infra import http_utils
    async def restricted(req):
        return SimpleNamespace(user_role="restricted")
    monkeypatch.setattr(http_utils, "get_auth_ctx", restricted)
    with pytest.raises(HTTPException) as error:
        asyncio.run(http_utils.get_admin_ctx(request()))
    assert error.value.status_code == 403


def test_websocket_origin_is_checked_before_auth(monkeypatch):
    from starlette.websockets import WebSocket
    from app.infra.http_utils import authenticate_websocket
    ws = WebSocket({"type": "websocket", "client": ("127.0.0.1", 1),
                    "headers": [(b"origin", b"https://evil.example"),
                                (b"host", b"127.0.0.1:8765")], "query_string": b""}, receive=lambda: None, send=lambda x: None)
    with pytest.raises(HTTPException) as error:
        asyncio.run(authenticate_websocket(ws))
    assert error.value.status_code == 403


def test_engine_loop_keeps_identity_and_receives_cancellation(monkeypatch):
    import threading
    import app.bootstrap as bootstrap
    from app.security.context import execution_role
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(bootstrap, "_LOOP", loop)
    async def scenario():
        started, stopped = threading.Event(), threading.Event()
        async def work():
            assert asyncio.get_running_loop() is loop
            assert execution_role.get() == "restricted"
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        token = execution_role.set("restricted")
        try:
            task = asyncio.create_task(bootstrap.await_engine(work()))
            assert await asyncio.to_thread(started.wait, 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert await asyncio.to_thread(stopped.wait, 1)
        finally:
            execution_role.reset(token)
    try:
        asyncio.run(scenario())
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
        loop.close()


def test_plan_restore_does_not_drop_unfinished_earlier_steps(tmp_path, monkeypatch):
    from app.services import tasks
    monkeypatch.setattr(tasks, "DB_PATH", tmp_path / "tasks.db")
    tasks._init(tasks.DB_PATH)
    saved = tasks.save_from_plan("t", "goal", [
        {"goal": "first", "done": False}, {"goal": "second", "done": True},
        {"goal": "third", "done": False}])
    assert [step["goal"] for step in tasks.plan_from_task(saved)] == ["first", "third"]


def test_durable_completed_node_is_not_replayed(tmp_path, monkeypatch):
    import copy
    from synapse_agent import SynapseGraph, SynapseState
    from synapse_agent.core import checkpoint_observer
    from app.durable_execution.executor import TaskExecutor
    from app.durable_execution.task_manager import TaskManager
    from app.services import integration
    from app import durable_execution
    manager = TaskManager(str(tmp_path / "tasks.db"))
    executor = TaskExecutor(manager)
    monkeypatch.setattr(integration, "_integration_state", dict(integration._integration_state))
    monkeypatch.setattr(durable_execution, "get_task_executor", lambda **kw: executor)
    monkeypatch.setattr(durable_execution, "get_task_manager", lambda: manager)
    # The handler's real graph restoration is exercised without a network/model.
    class FakeAgent:
        model = "test"
        sessions = {}
        def _lock_for(self, tid):
            return asyncio.Lock()
        _run_model_ctx = __import__("contextvars").ContextVar("test_model")
        _thread_id_ctx = __import__("contextvars").ContextVar("test_thread")
        def _run_cleanup(self):
            pass
        def _finalize(self, tid, state):
            return {"reply": state.final_output}
    agent = FakeAgent()
    graph = SynapseGraph()
    agent.app = graph
    effects = []
    @graph.node("first")
    async def first(state):
        effects.append("first")
        return state
    @graph.node("second")
    async def second(state):
        effects.append("second")
        state.final_output = "done"
        return state
    graph.add_edge("first", "second")
    graph.set_entry_point("first")
    async def scenario():
        snapshots = []
        async def observe(g, state, phase):
            if phase == "after_node" and state.next_node == "second":
                snapshots.append(copy.deepcopy(state))
                raise asyncio.CancelledError()
        token = checkpoint_observer.set(observe)
        try:
            with pytest.raises(asyncio.CancelledError):
                await graph.run(SynapseState(thread_id="t"))
        finally:
            checkpoint_observer.reset(token)
        task = manager.create_task("test", {}, thread_id="t", metadata={"auth_role": "restricted"})
        checkpoint = manager.save_checkpoint(task.task_id, thread_id="t", step=1,
            node_name="second", state={"graph_state": snapshots[0].model_dump(mode="json")},
            metadata={"phase": "after_node"})
        integration.init_durable_execution(lambda: agent)
        output = await executor._exec_handler(task, checkpoint)
        assert output == {"reply": "done"}
        assert effects == ["first", "second"]
    # Use this loop for the fake engine too.
    import app.bootstrap as bootstrap
    monkeypatch.setattr(bootstrap, "_LOOP", None)
    asyncio.run(scenario())


def test_role_applies_prompt_model_and_tool_allowlist(tmp_path, monkeypatch):
    from app.agent_engine import ToolAgent
    from app.memory.store import MemoryStore
    from app.orchestration.role_agent import AgentRole, RoleAgent
    from synapse_agent import BaseLLMAdapter, LLMResult
    seen = []
    class Recorder(BaseLLMAdapter):
        async def chat(self, messages, **kwargs):
            seen.append((messages, kwargs))
            return LLMResult(content="done", model="role-model")
    base = ToolAgent(llm_adapter=Recorder(), memory=MemoryStore(tmp_path / "memory.db"),
                     enable_planning=False, echo=False)
    base.router.register("role-model", Recorder())
    base._build_graph()
    role = AgentRole(name="reader", system_prompt="Read with care.",
                     model="role-model", tools=["read_file"], hitl_mode="strict")
    wrapped = RoleAgent(role, agent=base)
    asyncio.run(wrapped.run("hi", thread_id="role-test"))
    assert any(message.get("content") == role.system_prompt for message in seen[0][0])
    assert wrapped._agent._active_model() == base.model
    assert {spec.name for spec in wrapped._agent.registry.list_tools()} == {"read_file"}
    assert len(base.registry.list_tools()) > 1
    assert wrapped._agent.hitl_mode == "strict" and base.hitl_mode == "default"


def test_scheduler_thread_can_stop_and_join(monkeypatch):
    from app.services import scheduler
    monkeypatch.setattr(scheduler.automation_store, "sweep_stale_running", lambda: 0)
    instance = scheduler.AutomationScheduler(lambda: None, lambda coro, **kwargs: None)
    instance.start()
    instance.stop(timeout=1)
    assert not instance.is_alive()


def test_plugin_copy_failure_preserves_previous_install(tmp_path, monkeypatch):
    import shutil
    from app.plugins.manager import PluginManager
    from app.plugins.manifest import PluginManifest
    root, source = tmp_path / "plugins", tmp_path / "source"
    (root / "demo").mkdir(parents=True)
    (root / "demo" / "keep.txt").write_text("old")
    source.mkdir()
    manager = PluginManager(str(root))
    def fail_copy(*args, **kwargs):
        raise OSError("simulated copy failure")
    monkeypatch.setattr(shutil, "copytree", fail_copy)
    with pytest.raises(OSError):
        manager.install(PluginManifest(name="demo", version="1", entry_point="plugin", enabled=False), str(source))
    assert (root / "demo" / "keep.txt").read_text() == "old"


def test_event_bus_dispatches_wildcard_subscription():
    from app.infra.ws_manager import EventBus
    async def scenario():
        bus = EventBus()
        bus.init(asyncio.get_running_loop())
        received = asyncio.Event()
        async def on_event(topic, event):
            assert topic == "agent" and event == {"ready": True}
            received.set()
        bus.subscribe("*", on_event)
        bus.publish("agent", {"ready": True})
        await asyncio.wait_for(received.wait(), 1)
    asyncio.run(scenario())


def test_rag_api_and_tools_use_pipeline_result_types(monkeypatch):
    from app.api import chat as api_chat
    from app.services import integration
    from app import rag
    from app.rag.pipeline import RAGResult
    from app.rag.vector_store import VectorRecord
    from synapse_agent import ToolRegistry
    result = RAGResult("query", "query", ["content"], [VectorRecord("id", "content", [], score=0.9)])
    pipeline = SimpleNamespace(search=lambda *a, **kw: result, add_documents=lambda *a, **kw: 3)
    monkeypatch.setattr(api_chat, "_rag_components", lambda: (pipeline, None))
    req = request("127.0.0.1")
    req.scope["query_string"] = b"q=query"
    response = asyncio.run(api_chat.handle_rag_search(req, ctx=SimpleNamespace()))
    payload = json.loads(response.body)
    assert response.status_code == 200 and payload["data"]["count"] == 1
    assert payload["data"]["results"][0]["text"] == "content"
    monkeypatch.setattr(rag, "create_rag_pipeline", lambda **kw: pipeline)
    monkeypatch.setattr(integration, "_integration_state", dict(integration._integration_state))
    registry = ToolRegistry()
    integration.register_rag_tools(registry)
    assert "content" in registry.get("rag_search").func("query")
    assert "3" in registry.get("rag_add_document").func("document")


def test_eval_http_entry_awaits_runner(tmp_path, monkeypatch):
    from app.api.eval import handle_eval_run
    monkeypatch.chdir(tmp_path)
    req = request("127.0.0.1")
    req._body = json.dumps({"agent_type": "echo"}).encode()
    response = asyncio.run(handle_eval_run(req, ctx=SimpleNamespace()))
    assert response.status_code == 200
    payload = json.loads(response.body)
    assert payload["data"]["report"]["total_samples"] == 5


def test_qdrant_batches_have_stable_unique_ids_and_delete_any(monkeypatch):
    import sys
    from app.rag.vector_store import QdrantVectorStore, VectorRecord
    models = SimpleNamespace(**{name: lambda **kw: SimpleNamespace(**kw)
        for name in ("PointStruct", "Filter", "FieldCondition", "MatchAny")})
    monkeypatch.setitem(sys.modules, "qdrant_client.models", models)
    points, deleted = {}, []
    class Client:
        def upsert(self, collection_name, points):
            for point in points:
                saved[point.id] = point
        def delete(self, collection_name, points_selector):
            deleted.extend(points_selector.must[0].match.any)
    saved = points
    store = QdrantVectorStore(client=Client())
    first, second = VectorRecord("first", "one", [1.0]), VectorRecord("second", "two", [0.0])
    store.add([first])
    store.add([second])
    store.add([first])
    assert len(points) == 2
    assert {point.payload["id"] for point in points.values()} == {"first", "second"}
    store.delete(["first", "second"])
    assert deleted == ["first", "second"]


def test_worker_command_uses_package_module():
    from app.services.workers_mgr import WorkerManager
    command = WorkerManager()._cmd_for({"id": "test", "tools": []})
    assert command[1:3] == ["-m", "app.agent_worker"]


def test_unconfigured_model_returns_before_engine_run(monkeypatch):
    from app.api import chat as api_chat
    from app.models import models_config
    monkeypatch.setattr(models_config, "configured_default_model", lambda: "")
    req = request("127.0.0.1")
    req._body = json.dumps({"messages": [{"role": "user", "content": "hi"}]}).encode()
    response = asyncio.run(api_chat.handle_chat(req, ctx=SimpleNamespace()))
    assert response.status_code == 400
    assert json.loads(response.body)["error_code"] == "MODEL_NOT_CONFIGURED"


def test_api_key_still_works_when_jwt_auth_is_enabled(tmp_path, monkeypatch):
    import app.bootstrap as bootstrap
    import app.security.api_keys as keys
    from app.config import get_config
    from app.infra.http_utils import get_auth_ctx
    monkeypatch.chdir(tmp_path)
    manager = keys.APIKeyManager()
    _, secret = manager.generate_key("test", "user", role="restricted")
    monkeypatch.setattr(keys, "get_api_key_manager", lambda: manager)
    monkeypatch.setattr(bootstrap, "get_context", lambda: SimpleNamespace(a2a_token=""))
    monkeypatch.setattr(get_config().security, "enable_auth", True)
    assert asyncio.run(get_auth_ctx(request(token=secret))).user_role == "restricted"
    with pytest.raises(HTTPException):
        asyncio.run(get_auth_ctx(request("127.0.0.1")))


def test_saving_connection_does_not_choose_default(tmp_path, monkeypatch):
    import app.config.models as models
    monkeypatch.setattr(models, "MODELS_FILE", tmp_path / "models.json")
    monkeypatch.setattr(models, "notify_config_change", lambda *a: None)
    models.upsert_connection({"id": "test", "base_url": "https://example.invalid/v1",
                              "api_key": "test-secret", "models": ["first", "second"]})
    assert models.load_models()["default_model"] is None


def test_model_delete_obeys_configuration_edit_switch(monkeypatch):
    from app.api.models import handle_models_config_delete
    from app.config import get_config
    monkeypatch.setattr(get_config().security, "allow_model_config_edit", False)
    response = asyncio.run(handle_models_config_delete(request(), ctx=SimpleNamespace()))
    assert response.status_code == 403


def test_fallback_uses_the_explicit_model(monkeypatch):
    from app.api.chat import _fallback_chat
    calls = []
    def call(messages, model):
        calls.append((messages, model))
        return "OK"
    ctx = SimpleNamespace(svc=SimpleNamespace(build_fallback_prompt=lambda text: [
        {"role": "user", "content": text}], call_deepseek=call))
    response = asyncio.run(_fallback_chat(ctx, "hi", "unavailable", model="selected-model"))
    assert response.status_code == 200 and calls[0][1] == "selected-model"
