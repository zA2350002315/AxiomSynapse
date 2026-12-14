"""Regression cases for approval, recovery, local replay and short-lived stores."""
import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.api import session_recovery as api_session_recovery
from app.memory import session_checkpoint as checkpoints
from app.memory.store import MemoryStore
from app.memory.transcript_store import TranscriptStore
from app.program.lifecycle import capture_environment, environment_change, file_digest
from app.program.schema import ProgramArtifact
from synapse_agent import ToolRegistry
from tests.test_program_lifecycle import build_task_engine, finish


def test_in_place_output_remains_a_tracked_input(tmp_path):
    path = tmp_path / "document.txt"
    path.write_text("before transformation", encoding="utf-8")
    before = file_digest(path)
    path.write_text("checked result", encoding="utf-8")
    registry = ToolRegistry()
    @registry.tool
    def read_file(path: str) -> str:
        return Path(path).read_text(encoding="utf-8")
    calls = [{"name": "read_file", "args": {"path": str(path)}, "inputs": {str(path): before}}]
    environment = capture_environment(registry, calls, tmp_path, [str(path)])
    artifact = ProgramArtifact(id="in-place", nodes=[], provenance={"environment": environment})
    assert environment_change(artifact, registry, tmp_path) is None
    path.write_text("new user edits that must not be overwritten", encoding="utf-8")
    assert environment_change(artifact, registry, tmp_path) is not None


@pytest.mark.parametrize("corrupt", [False, True])
def test_resumed_program_still_runs_artifact_acceptance(tmp_path, monkeypatch, corrupt):
    engine, _, _, _, output = build_task_engine(tmp_path, monkeypatch)
    task = "统计 input.txt 的行数并生成 report.json"
    async def scenario():
        await engine.run("original", task)
        await engine.save_session_program("original", [str(output)])
        engine.hitl_mode = "strict"
        engine._build_graph()
        result = await engine.run("approval", task)
        assert result.get("pending"), result
        if corrupt:
            def bad_report(source, output_path):
                Path(output_path).write_text('{"count":99}', encoding="utf-8")
                return {"output_path": output_path}
            engine.registry.get("write_report").func = bad_report
        for _ in range(4):
            result = await engine.resume("approval", "approve")
            if not result.get("pending"):
                break
        assert not result.get("pending"), result
        if corrupt:
            assert result.get("error"), result
            assert result["program"]["status"] == "failed"
        else:
            assert result["program"]["status"] == "verified"
        await finish(engine)
    asyncio.run(scenario())


@pytest.mark.parametrize("version", [1, 2])
def test_paused_old_program_cannot_disable_or_overwrite_new_version(tmp_path, monkeypatch, version):
    engine, _, _, _, output = build_task_engine(tmp_path, monkeypatch)
    task = "统计 input.txt 的行数并生成 report.json"
    async def scenario():
        await engine.run("original", task)
        saved = await engine.save_session_program("original", [str(output)])
        engine.hitl_mode = "strict"
        assert (await engine.run("paused", task)).get("pending")
        new = engine._programs[saved["id"]].model_copy(update={"version": version}, deep=True)
        new.task["description"] = "replacement definition"
        engine.register_program(new)
        assert saved["id"] in engine._routable_programs
        def bad_report(source, output_path):
            Path(output_path).write_text('{"count":99}', encoding="utf-8")
            return {"output_path": output_path}
        engine.registry.get("write_report").func = bad_report
        for _ in range(4):
            result = await engine.resume("paused", "approve")
            if not result.get("pending"):
                break
        assert result["program"]["status"] == "failed"
        assert result["program"]["version"] == 1
        current = engine._programs[saved["id"]]
        assert current.version == version
        assert current.task["description"] == "replacement definition"
        assert current.provenance.invalid_reason is None
        assert saved["id"] in engine._routable_programs
        disk = json.loads((tmp_path / "programs" / f'{saved["id"]}.json').read_text(encoding="utf-8"))
        assert disk["version"] == version
        assert disk["task"]["description"] == "replacement definition"
        assert disk["provenance"]["invalid_reason"] is None
        await finish(engine)
    asyncio.run(scenario())


def test_rejected_program_approval_does_not_run_or_disable_program(tmp_path, monkeypatch):
    engine, _, calls, _, output = build_task_engine(tmp_path, monkeypatch)
    task = "统计 input.txt 的行数并生成 report.json"
    async def scenario():
        await engine.run("original", task)
        saved = await engine.save_session_program("original", [str(output)])
        engine.hitl_mode = "strict"
        assert (await engine.run("rejected", task)).get("pending")
        result = await engine.resume("rejected", "reject")
        assert not result.get("pending")
        assert "拒绝" in result["reply"]
        assert len(calls) == 1
        assert saved["id"] in engine._routable_programs
        assert engine._programs[saved["id"]].provenance.invalid_reason is None
        await finish(engine)
    asyncio.run(scenario())


def test_local_graph_keeps_default_context_and_observes_approval_changes(tmp_path, monkeypatch):
    from app.graph_runtime import build_graph
    from app.graph_runtime.context import NodeContext
    from app.graph_runtime.nodes.routing import requires_approval
    engine, *_ = build_task_engine(tmp_path, monkeypatch)
    default_ctx = engine._node_ctx
    local_ctx = NodeContext.from_agent(engine)
    artifact = ProgramArtifact(id="local", nodes=[{"id": "read", "kind": "tool", "tool": "read_file"}])
    spec = artifact.to_graph_spec()
    build_graph(engine, spec=spec, assign_global=False)
    assert engine._node_ctx is default_ctx
    assert not any(n.get("__tool_approval_gate__") for n in spec["nodes"])
    engine.set_hitl_mode("strict")
    assert local_ctx.hitl_mode == "full"
    assert requires_approval({"action": "read_file"}, local_ctx, set())
    asyncio.run(finish(engine))


@pytest.mark.parametrize("corrupt", [False, True])
def test_durable_program_approval_keeps_artifact_acceptance(tmp_path, monkeypatch, corrupt):
    from app.services import integration
    from app import bootstrap, durable_execution
    from app.durable_execution.executor import TaskExecutor
    from app.durable_execution.task_manager import TaskManager
    engine, _, _, _, output = build_task_engine(tmp_path, monkeypatch)
    manager = TaskManager(str(tmp_path / "durable.db"))
    executor = TaskExecutor(manager)
    monkeypatch.setattr(durable_execution, "get_task_executor", lambda **kw: executor)
    monkeypatch.setattr(durable_execution, "get_task_manager", lambda: manager)
    monkeypatch.setattr(integration, "_integration_state", dict(integration._integration_state))
    monkeypatch.setattr(bootstrap, "await_engine", lambda coro: coro)
    task_text = "统计 input.txt 的行数并生成 report.json"
    async def scenario():
        await engine.run("original", task_text)
        saved = await engine.save_session_program("original", [str(output)])
        engine.hitl_mode = "strict"
        assert (await engine.run("durable", task_text)).get("pending")
        if corrupt:
            def bad_report(source, output_path):
                Path(output_path).write_text('{"count":99}', encoding="utf-8")
                return {"output_path": output_path}
            engine.registry.get("write_report").func = bad_report
        task = manager.create_task("program", {}, thread_id="durable",
            metadata={"auth_role": "admin", "approval_decision": "approve"})
        state = engine.sessions["durable"]
        checkpoint = manager.save_checkpoint(task.task_id, thread_id="durable", step=state.step_count,
            node_name=state.next_node or "", state={"graph_state": state.model_dump(mode="json"),
                "graph_spec": engine._thread_apps["durable"].execution_spec}, metadata={"phase": "after_node"})
        engine._thread_apps.clear()
        engine.sessions.pop("durable")
        integration.init_durable_execution(lambda: engine)
        for _ in range(4):
            result = await executor._exec_handler(task, checkpoint)
            if not result.get("pending"):
                break
            checkpoint = manager.get_latest_checkpoint(task.task_id)
        assert result["program"]["id"] == saved["id"]
        assert result["program"]["status"] == ("failed" if corrupt else "verified")
        assert bool(result.get("error")) == corrupt
        await finish(engine)
    asyncio.run(scenario())


def test_register_write_failure_keeps_previous_program(tmp_path, monkeypatch):
    engine, *_ = build_task_engine(tmp_path, monkeypatch)
    old = ProgramArtifact(id="stable", nodes=[{"id": "answer", "kind": "answer", "template": "old"}])
    engine.register_program(old)
    fresh = old.model_copy(update={"version": 2})
    monkeypatch.setattr(engine, "_persist_artifact", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        engine.register_program(fresh)
    assert engine._programs["stable"].version == 1
    asyncio.run(finish(engine))


def test_failed_registration_cannot_mutate_registered_instance(tmp_path, monkeypatch):
    engine, *_ = build_task_engine(tmp_path, monkeypatch)
    engine.register_program(ProgramArtifact(id="stable", nodes=[{"id": "answer", "kind": "answer"}]))
    old = engine._programs["stable"]
    monkeypatch.setattr(engine, "_persist_artifact", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        engine.register_program(old, verified_ok=True)
    assert not old.provenance.run_verified
    assert not engine._programs["stable"].provenance.run_verified
    asyncio.run(finish(engine))


def test_duplicate_node_ids_are_rejected_before_registration(tmp_path, monkeypatch):
    engine, *_ = build_task_engine(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="重复"):
        engine.register_program({"id": "duplicate", "nodes": [
            {"id": "answer", "kind": "answer"}, {"id": "answer", "kind": "answer"}]})
    assert not engine._programs
    assert not (tmp_path / "programs" / "duplicate.json").exists()
    asyncio.run(finish(engine))


def test_invalid_identifier_cannot_poison_registry_listing(tmp_path, monkeypatch):
    engine, *_ = build_task_engine(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        engine.register_program({"id": "../escape", "nodes": [{"id": "a", "kind": "answer"}]})
    assert engine.list_programs() == []
    asyncio.run(finish(engine))


@pytest.mark.parametrize("operation", ["recover", "discard"])
def test_recovery_cannot_mutate_a_running_request(monkeypatch, operation):
    store = checkpoints.get_store()
    store.upsert(checkpoints.SessionCheckpoint(thread_id="active", status=checkpoints.SessionStatus.RUNNING))
    context = SimpleNamespace(running={"active": SimpleNamespace(done=lambda: False)})
    handler = (api_session_recovery.handle_recover_session if operation == "recover"
               else api_session_recovery.handle_discard_session)
    response = asyncio.run(handler(None, "active", context))
    assert response.status_code == 409
    assert store.get("active").status == checkpoints.SessionStatus.RUNNING


@pytest.mark.parametrize("factory", [MemoryStore, TranscriptStore, checkpoints.SessionCheckpointStore])
def test_short_lived_store_connection_is_closed(tmp_path, factory):
    store = factory(str(tmp_path / "store.db"))
    connect = store._get_conn if isinstance(store, checkpoints.SessionCheckpointStore) else store._conn
    with connect() as connection:
        connection.execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


@pytest.mark.parametrize("operation", ["recover", "discard"])
def test_recovery_read_failure_is_not_reported_as_missing(monkeypatch, operation):
    store = checkpoints.get_store()
    monkeypatch.setattr(store, "get", Mock(side_effect=sqlite3.OperationalError("locked")))
    handler = (api_session_recovery.handle_recover_session if operation == "recover"
               else api_session_recovery.handle_discard_session)
    response = asyncio.run(handler(None, "thread", None))
    assert response.status_code == 503
    assert json.loads(response.body)["error_code"] == "RECOVERY_LOAD_FAILED"


@pytest.mark.parametrize("operation", ["recover", "discard"])
def test_recovery_cannot_overwrite_a_changed_checkpoint(monkeypatch, operation):
    store = checkpoints.get_store()
    store.upsert(checkpoints.SessionCheckpoint(thread_id="thread", status=checkpoints.SessionStatus.INTERRUPTED))
    original_get = store.get
    def concurrent_get(tid):
        old = original_get(tid)
        store.upsert(checkpoints.SessionCheckpoint(thread_id=tid, status=checkpoints.SessionStatus.COMPLETED))
        return old
    monkeypatch.setattr(store, "get", concurrent_get)
    handler = (api_session_recovery.handle_recover_session if operation == "recover"
               else api_session_recovery.handle_discard_session)
    response = asyncio.run(handler(None, "thread", SimpleNamespace(user_id="local", user_role="admin")))
    assert response.status_code == 409
    assert json.loads(response.body)["error_code"] == "STATE_CHANGED"
    assert original_get("thread").status == checkpoints.SessionStatus.COMPLETED


@pytest.mark.parametrize("operation", ["recover", "discard"])
def test_recovery_respects_engine_lock_without_http_task(operation):
    lock = SimpleNamespace(locked=lambda: True)
    context = SimpleNamespace(agent=SimpleNamespace(_thread_locks={"thread": lock}))
    handler = (api_session_recovery.handle_recover_session if operation == "recover"
               else api_session_recovery.handle_discard_session)
    response = asyncio.run(handler(None, "thread", context))
    assert response.status_code == 409
    assert json.loads(response.body)["error_code"] == "THREAD_BUSY"


def test_discard_write_failure_keeps_checkpoint(monkeypatch):
    store = checkpoints.get_store()
    store.upsert(checkpoints.SessionCheckpoint(thread_id="thread", status=checkpoints.SessionStatus.INTERRUPTED))
    monkeypatch.setattr(store, "delete", Mock(side_effect=sqlite3.OperationalError("locked")))
    response = asyncio.run(api_session_recovery.handle_discard_session(
        None, "thread", SimpleNamespace(user_id="local", user_role="admin")))
    assert response.status_code == 503
    assert store.get("thread").status == checkpoints.SessionStatus.INTERRUPTED


@pytest.mark.parametrize("factory", [MemoryStore, TranscriptStore, checkpoints.SessionCheckpointStore])
def test_store_context_rolls_back_and_closes_on_exception(tmp_path, factory):
    store = factory(str(tmp_path / "store.db"))
    connect = store._get_conn if isinstance(store, checkpoints.SessionCheckpointStore) else store._conn
    with connect() as connection:
        connection.execute("CREATE TABLE rollback_check(value TEXT)")
    with pytest.raises(RuntimeError):
        with connect() as connection:
            connection.execute("INSERT INTO rollback_check VALUES('must roll back')")
            raise RuntimeError("interrupted operation")
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")
    with connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM rollback_check").fetchone()[0] == 0


def test_generated_output_read_after_write_is_not_external_input(tmp_path):
    source, output = tmp_path / "source.txt", tmp_path / "generated.txt"
    source.write_text("original", encoding="utf-8")
    output.write_text("generated", encoding="utf-8")
    registry = ToolRegistry()
    registry.register(lambda path: path, name="read_file")
    registry.register(lambda path: path, name="write_file")
    calls = [
        {"name": "read_file", "args": {"path": str(source)}, "inputs": {str(source): file_digest(source)}},
        {"name": "write_file", "args": {"path": str(output)}, "ok": True, "outputs": [str(output)], "outputs_before": {str(output): None}},
        {"name": "read_file", "args": {"path": str(output)}, "inputs": {str(output): file_digest(output)}},
    ]
    environment = capture_environment(registry, calls, tmp_path, [str(output)])
    assert str(output) not in environment["inputs"]
    output.unlink()
    artifact = ProgramArtifact(id="generated", nodes=[], provenance={"environment": environment})
    assert environment_change(artifact, registry, tmp_path) is None
    source.write_text("changed", encoding="utf-8")
    assert "输入已变化" in environment_change(artifact, registry, tmp_path)


def test_existing_output_read_before_or_after_overwrite_remains_input(tmp_path):
    path = tmp_path / "existing.txt"
    path.write_text("final", encoding="utf-8")
    registry = ToolRegistry()
    registry.register(lambda path: path, name="read_file")
    registry.register(lambda path: path, name="write_file")
    write = {"name": "write_file", "args": {"path": str(path)}, "ok": True,
             "outputs": [str(path)], "outputs_before": {str(path): "old-digest"}}
    read = {"name": "read_file", "args": {"path": str(path)}, "inputs": {str(path): file_digest(path)}}
    for calls in ([read, write, read], [write, read]):
        environment = capture_environment(registry, calls, tmp_path, [str(path)])
        assert str(path) in environment["inputs"]
        artifact = ProgramArtifact(id="existing", nodes=[], provenance={"environment": environment})
        path.write_text("changed", encoding="utf-8")
        assert "输入已变化" in environment_change(artifact, registry, tmp_path)
        path.write_text("final", encoding="utf-8")


def test_generated_output_inspection_allows_real_program_reuse(tmp_path, monkeypatch):
    from synapse_agent import LLMResult
    engine, adapter, writes, source, output = build_task_engine(tmp_path, monkeypatch)
    task = "统计 input.txt 的行数并生成 report.json"
    script = [
        ("read_file", {"path": str(source)}),
        ("write_report", {"source": str(source), "output_path": str(output)}),
        ("read_file", {"path": str(output)}),
    ]
    async def chat(messages, **kwargs):
        if not script:
            return LLMResult(content="报告已完成", model="fixture")
        name, args = script.pop(0)
        return LLMResult(content="", model="fixture", tool_calls=[{"id": name, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}])
    adapter.chat = chat
    async def scenario():
        try:
            first = await engine.run("original", task)
            assert not first.get("error"), first
            await engine.save_session_program("original", [str(output)])
            output.unlink()
            result = await engine.run("reused", task)
            assert result["program"]["status"] == "verified", result
            assert json.loads(output.read_text()) == {"count": 2}
            assert len(writes) == 2
            source.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
            changed = await engine.run("changed", task)
            assert changed["program"]["status"] == "invalidated"
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_unproven_legacy_write_keeps_output_as_input(tmp_path):
    path = tmp_path / "output.txt"
    path.write_text("result", encoding="utf-8")
    registry = ToolRegistry()
    registry.register(lambda path: path, name="read_file")
    registry.register(lambda path: path, name="write_file")
    calls = [{"name": "write_file", "args": {"path": str(path)}, "ok": True, "outputs": [str(path)]},
             {"name": "read_file", "args": {"path": str(path)}}]
    environment = capture_environment(registry, calls, tmp_path, [str(path)])
    assert str(path) in environment["inputs"]


def test_write_output_snapshot_distinguishes_missing_from_empty(tmp_path):
    from app.program.lifecycle import output_paths
    from app.graph_runtime.recovery import snapshot_outputs
    path = tmp_path / "report.txt"
    missing = output_paths("write_file", {"path": str(path)}, "", tmp_path, include_missing=True)
    assert snapshot_outputs(missing) == {str(path): None}
    path.write_text("", encoding="utf-8")
    existing = output_paths("write_file", {"path": str(path)}, "", tmp_path, include_missing=True)
    assert snapshot_outputs(existing)[str(path)] == file_digest(path)


def test_unavailable_output_snapshot_does_not_prove_new_file(tmp_path, monkeypatch):
    from app.graph_runtime.recovery import snapshot_outputs
    import app.program.lifecycle as lifecycle
    path = tmp_path / "output.txt"
    path.write_text("result", encoding="utf-8")
    def inaccessible(_path):
        raise PermissionError("denied")
    monkeypatch.setattr(lifecycle, "input_digest", inaccessible)
    assert snapshot_outputs([str(path)]) == {str(path): "unavailable"}
