"""Regression coverage for uncertain effects, recovery and replay dependencies."""
import asyncio
import json
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.api import session_recovery as api_session_recovery
from app.memory import session_checkpoint
from app.graph_runtime.recovery import recovery_for
from app.program.lifecycle import capture_environment, environment_change
from app.program.schema import ProgramArtifact
from synapse_agent import ToolRegistry
from synapse_agent.tools import tool_error


def test_sync_timeout_reports_thread_may_still_run(monkeypatch):
    monkeypatch.setenv("SA_TOOL_TIMEOUT", "0.02")
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    def slow_write() -> str:
        started.set()
        release.wait(2)
        finished.set()
        return "written"
    registry = ToolRegistry()
    registry.register(slow_write, read_only=False)
    async def scenario():
        try:
            result = await registry.acall("slow_write")
            assert started.is_set() and not finished.is_set()
            failure = json.loads(result.error)
            assert failure["error_code"] == "tool_timeout"
            assert "可能仍在运行" in failure["message"]
            assert "已取消" not in failure["message"]
        finally:
            release.set()
    asyncio.run(scenario())


def test_default_tool_timeout_is_unlimited():
    from app.config.base import ToolsConfig
    assert ToolsConfig().tool_timeout == 0


@pytest.mark.parametrize("read_only,action", [(True, "retry_later"), (False, "inspect_state")])
def test_sync_timeout_recovery_respects_read_only(monkeypatch, read_only, action):
    monkeypatch.setenv("SA_TOOL_TIMEOUT", "0.01")
    def work() -> str:
        time.sleep(0.05)
        return "done"
    registry = ToolRegistry()
    registry.register(work, read_only=read_only)
    result = asyncio.run(registry.acall("work"))
    assert not result.ok
    assert recovery_for({"name": "work", "error": result.error, "read_only": read_only})["action"] == action


@pytest.mark.parametrize("setting", ["0", None])
def test_sync_tool_has_no_hidden_default_timeout(monkeypatch, setting):
    if setting is None:
        monkeypatch.delenv("SA_TOOL_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("SA_TOOL_TIMEOUT", setting)
    original_wait_for = asyncio.wait_for
    async def simulate_long_running(awaitable, timeout):
        return await original_wait_for(awaitable, 0.01 if timeout == 30 else timeout)
    monkeypatch.setattr(asyncio, "wait_for", simulate_long_running)
    def work() -> str:
        time.sleep(0.05)
        return "finished"
    registry = ToolRegistry()
    registry.register(work, read_only=True)
    result = asyncio.run(registry.acall("work"))
    assert result.ok and result.result == "finished"


def test_graph_tool_timeout_zero_means_unlimited(tmp_path, monkeypatch):
    from app.graph_runtime.nodes import tools as tool_nodes
    from tests.test_agent_engine import tc
    from tests.test_memory import make_agent
    agent = make_agent(tmp_path, [tc("wait_once", {}), "完成"], enable_verification=False)
    async def wait_once() -> str:
        await asyncio.sleep(0.01)
        return "finished"
    agent.registry.register(wait_once, read_only=True)
    monkeypatch.setattr(tool_nodes, "get_config", lambda: SimpleNamespace(
        tools=SimpleNamespace(tool_timeout=0), server=SimpleNamespace(io_workers=2)))
    asyncio.run(agent.run("no-timeout", "执行工具"))
    assert agent.sessions["no-timeout"].tool_calls_log[0]["ok"] is True


def test_tool_timeout_environment_applies_to_async_tools(tmp_path, monkeypatch):
    from app.graph_runtime.nodes import tools as tool_nodes
    from tests.test_agent_engine import tc
    from tests.test_memory import make_agent
    monkeypatch.setenv("SA_TOOL_TIMEOUT", "0.001")
    agent = make_agent(tmp_path, [tc("wait_once", {}), "完成"], enable_verification=False)
    async def wait_once() -> str:
        await asyncio.sleep(0.05)
        return "finished"
    agent.registry.register(wait_once, read_only=True)
    monkeypatch.setattr(tool_nodes, "get_config", lambda: SimpleNamespace(
        tools=SimpleNamespace(tool_timeout=1), server=SimpleNamespace(io_workers=2)))
    asyncio.run(agent.run("env-timeout", "执行工具"))
    entry = agent.sessions["env-timeout"].tool_calls_log[0]
    assert entry["ok"] is False and entry["error_code"] == "timeout"


@pytest.mark.parametrize("read_only", [True, False])
def test_registry_async_tool_honors_explicit_timeout(monkeypatch, read_only):
    monkeypatch.setenv("SA_TOOL_TIMEOUT", "0.001")
    registry = ToolRegistry()
    async def wait_once() -> str:
        await asyncio.sleep(0.05)
        return "finished"
    registry.register(wait_once, read_only=read_only)
    result = asyncio.run(registry.acall("wait_once"))
    assert result.ok is False
    failure = json.loads(result.error)
    assert failure["error_code"] == "timeout"
    assert "0.001" in failure["message"]
    assert failure["retryable"] is read_only


@pytest.mark.parametrize("read_only,action", [(True, "retry_later"), (False, "inspect_state"), (None, "inspect_state")])
def test_rate_limited_writes_require_state_inspection(read_only, action):
    error = tool_error("rate_limited", "等待后重试", retryable=True, retry_after=3)
    result = recovery_for({"name": "remote", "error": error, "read_only": read_only})
    assert result["action"] == action
    assert result["retry_after"] == 3


def test_interrupted_list_reports_store_failure(monkeypatch):
    store = session_checkpoint.get_store()
    monkeypatch.setattr(store, "list_by_status", Mock(side_effect=sqlite3.OperationalError("database locked")))
    response = asyncio.run(api_session_recovery.handle_list_interrupted(None, None))
    assert response.status_code == 503
    assert json.loads(response.body)["error_code"] == "RECOVERY_LOAD_FAILED"


def test_nested_file_changes_invalidate_directory_input(tmp_path):
    nested = tmp_path / "inputs" / "nested"
    nested.mkdir(parents=True)
    source = nested / "input.txt"
    source.write_text("before", encoding="utf-8")
    registry = ToolRegistry()
    def search_files(path: str) -> str:
        return path
    registry.register(search_files, read_only=True)
    calls = [{"name": "search_files", "args": {"path": str(nested.parent)}}]
    environment = capture_environment(registry, calls, tmp_path, [])
    artifact = ProgramArtifact(id="nested", nodes=[], provenance={"environment": environment})
    assert environment_change(artifact, registry, tmp_path) is None
    source.write_text("after", encoding="utf-8")
    assert "输入已变化" in environment_change(artifact, registry, tmp_path)


@pytest.mark.parametrize("name,key", [("glob_files", "root_dir"), ("read_document", "input_path")])
def test_common_read_path_arguments_are_tracked(tmp_path, name, key):
    source = tmp_path / "input.txt"
    source.write_text("before", encoding="utf-8")
    registry = ToolRegistry()
    registry.register(lambda **kwargs: "ok", name=name, schema={"type": "object", "properties": {}}, read_only=True)
    environment = capture_environment(registry, [{"name": name, "args": {key: str(source)}}], tmp_path, [])
    artifact = ProgramArtifact(id="path", nodes=[], provenance={"environment": environment})
    source.write_text("after", encoding="utf-8")
    assert "输入已变化" in environment_change(artifact, registry, tmp_path)


def test_changed_tool_implementation_invalidates_program(tmp_path):
    registry = ToolRegistry()
    def read_file(path: str) -> str:
        return "first implementation"
    def replacement(path: str) -> str:
        return "changed implementation"
    registry.register(read_file, read_only=True)
    environment = capture_environment(registry, [{"name": "read_file", "args": {}}], tmp_path, [])
    artifact = ProgramArtifact(id="impl", nodes=[], provenance={"environment": environment})
    assert environment_change(artifact, registry, tmp_path) is None
    registry.get("read_file").func = replacement
    assert "工具" in environment_change(artifact, registry, tmp_path)


def test_removed_tool_invalidates_program_without_crashing(tmp_path):
    registry = ToolRegistry()
    def read_file(path: str) -> str:
        return path
    registry.register(read_file, read_only=True)
    environment = capture_environment(registry, [{"name": "read_file", "args": {}}], tmp_path, [])
    artifact = ProgramArtifact(id="removed", nodes=[], provenance={"environment": environment})
    registry.unregister("read_file")
    assert "已不可用" in environment_change(artifact, registry, tmp_path)


def test_old_environment_without_implementation_evidence_invalidates(tmp_path):
    import hashlib
    registry = ToolRegistry()
    def read_file(path: str) -> str:
        return path
    registry.register(read_file, read_only=True)
    spec = registry.get("read_file")
    old = {"parameters": spec.parameters, "source": spec.source, "read_only": spec.read_only}
    signature = hashlib.sha256(json.dumps(old, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    environment = {"workdir": str(tmp_path.resolve()), "tools": {"read_file": signature}, "inputs": {}}
    artifact = ProgramArtifact(id="old", nodes=[], provenance={"environment": environment})
    assert "工具" in environment_change(artifact, registry, tmp_path)


def test_tool_implementation_fingerprint_is_stable_across_processes():
    from app.program.lifecycle import file_digest, tool_signature
    from synapse_agent.tools import ToolSpec
    spec = ToolSpec(name="digest", description="", parameters={}, func=file_digest)
    code = ("from app.program.lifecycle import file_digest,tool_signature; "
            "from synapse_agent.tools import ToolSpec; "
            "print(tool_signature(ToolSpec(name='digest',description='',parameters={},func=file_digest)))")
    other = subprocess.check_output([sys.executable, "-c", code], text=True).strip()
    assert tool_signature(spec) == other


def test_recursive_input_excludes_actual_output(tmp_path):
    from app.program.lifecycle import file_digest
    root = tmp_path / "inputs"
    root.mkdir()
    source, output = root / "input.txt", root / "report.txt"
    source.write_text("input", encoding="utf-8")
    output.write_text("first report", encoding="utf-8")
    registry = ToolRegistry()
    def search_files(path: str) -> str:
        return path
    registry.register(search_files, read_only=True)
    environment = capture_environment(registry, [{"name": "search_files", "args": {"path": str(root)}}], tmp_path, [str(output)])
    artifact = ProgramArtifact(id="output", nodes=[], acceptance={"artifacts": [{"path": str(output), "sha256": file_digest(output)}]},
                               provenance={"environment": environment})
    output.write_text("new report", encoding="utf-8")
    assert environment_change(artifact, registry, tmp_path) is None
    source.write_text("changed input", encoding="utf-8")
    assert "输入已变化" in environment_change(artifact, registry, tmp_path)


def test_program_environment_scan_does_not_block_event_loop(tmp_path, monkeypatch):
    from app.program import lifecycle
    from tests.test_program_lifecycle import build_task_engine, finish
    engine, _, _, _, output = build_task_engine(tmp_path, monkeypatch)
    task = "统计 input.txt 的行数并生成 report.json"
    capture = lifecycle.capture_environment
    entered, release, timed_out = threading.Event(), threading.Event(), threading.Event()
    def slow_capture(*args, **kwargs):
        entered.set()
        if not release.wait(2):
            timed_out.set()
        return capture(*args, **kwargs)
    async def scenario():
        await engine.run("scan", task)
        monkeypatch.setattr(lifecycle, "capture_environment", slow_capture)
        saving = asyncio.create_task(engine.save_session_program("scan", [str(output)]))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            await asyncio.wait_for(asyncio.sleep(0.02), 0.5)
            assert not timed_out.is_set()
        finally:
            release.set()
        await saving
        await finish(engine)
    asyncio.run(scenario())


def test_mcp_readonly_annotation_and_server_version_are_preserved(tmp_path):
    from app.mcp.adapter import MCPToolAdapter
    code = '''from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
server = MCPServer("annotated", version="1.0")
@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def lookup(query: str) -> str:
    return query
server.run(transport="stdio")
'''
    async def scenario():
        registry = ToolRegistry()
        async with MCPToolAdapter([sys.executable, "-c", code], name="annotated") as adapter:
            adapter.register_to_synapse(registry)
            spec = registry.get("lookup")
            assert spec.read_only is True
            assert spec.source_version == adapter._server_info["version"]
            environment = capture_environment(registry, [{"name": "lookup", "args": {"query": "x"}}], tmp_path, [])
            artifact = ProgramArtifact(id="mcp", nodes=[], provenance={"environment": environment})
            spec.source_version += ".changed"
            assert "工具" in environment_change(artifact, registry, tmp_path)
    asyncio.run(scenario())


def test_task_panel_does_not_hide_checkpoint_read_failure(monkeypatch):
    from unittest.mock import AsyncMock
    from app.api import chat as api_chat
    from app.agent_engine.program_mixin import ProgramMixin
    from starlette.requests import Request
    store = session_checkpoint.get_store()
    monkeypatch.setattr(store, "get", Mock(side_effect=sqlite3.OperationalError("locked")))
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)
    agent = SimpleNamespace(sessions={}, saver=SimpleNamespace(load=AsyncMock(return_value=None)))
    agent.program_session = lambda tid: ProgramMixin.program_session(agent, tid)
    ctx = SimpleNamespace(agent=agent, ensure_agent=lambda: "")
    request = Request({"type": "http", "method": "GET", "path": "/api/program",
                       "headers": [], "query_string": b"thread_id=thread"})
    response = asyncio.run(api_chat.handle_program(request, ctx))
    assert response.status_code == 503
    assert json.loads(response.body)["error_code"] == "RECOVERY_LOAD_FAILED"


def test_durable_checkpoint_write_does_not_block_event_loop(tmp_path, monkeypatch):
    from app.services import integration
    from app import bootstrap, durable_execution
    from app.durable_execution.executor import TaskExecutor
    from app.durable_execution.task_manager import TaskManager
    from synapse_agent import SynapseGraph, SynapseState
    manager = TaskManager(str(tmp_path / "tasks.db"))
    executor = TaskExecutor(manager)
    task = manager.create_task("test", {}, thread_id="thread")
    save = manager.save_checkpoint
    entered, release, timed_out = threading.Event(), threading.Event(), threading.Event()
    def slow_save(*args, **kwargs):
        entered.set()
        if not release.wait(2):
            timed_out.set()
        return save(*args, **kwargs)
    monkeypatch.setattr(manager, "save_checkpoint", slow_save)
    monkeypatch.setattr(durable_execution, "get_task_executor", lambda **kwargs: executor)
    monkeypatch.setattr(durable_execution, "get_task_manager", lambda: manager)
    monkeypatch.setattr(integration, "_integration_state", dict(integration._integration_state))
    monkeypatch.setattr(bootstrap, "await_engine", lambda coro: coro)
    graph = SynapseGraph()
    executions = []
    @graph.node("done")
    async def done(state):
        executions.append(state.thread_id)
        state.final_output = "done"
        return state
    graph.set_entry_point("done")
    async def run(thread_id, query, **kwargs):
        state = await graph.run(SynapseState(thread_id=thread_id))
        return {"reply": state.final_output}
    integration.init_durable_execution(lambda: SimpleNamespace(run=run))
    async def scenario():
        running = asyncio.create_task(executor._exec_handler(task, None))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            await asyncio.wait_for(asyncio.sleep(0.02), 0.5)
            assert not timed_out.is_set()
        finally:
            release.set()
        result = await running
        assert result["reply"] == "done"
        started_write, release_write, finished_write = threading.Event(), threading.Event(), threading.Event()
        def blocking_save(*args, **kwargs):
            started_write.set()
            release_write.wait(2)
            try:
                return save(*args, **kwargs)
            finally:
                finished_write.set()
        monkeypatch.setattr(manager, "save_checkpoint", blocking_save)
        next_task = manager.create_task("cancel", {}, thread_id="cancelled")
        running = asyncio.create_task(executor._exec_handler(next_task, None))
        try:
            assert await asyncio.to_thread(started_write.wait, 1)
            running.cancel()
            await asyncio.sleep(0.02)
            assert not running.done()
        finally:
            release_write.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert finished_write.is_set()
        assert executions == ["thread"]
        assert manager.get_latest_checkpoint(next_task.task_id).metadata["phase"] == "before_node"
    asyncio.run(scenario())
