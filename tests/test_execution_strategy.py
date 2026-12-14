import asyncio
import json

import pytest

from synapse_agent import ToolRegistry
from synapse_agent.tools import tool_error
from tests.test_agent_engine import tc
from tests.test_memory import make_agent


def test_error_contract_is_failure_and_preserves_retry_metadata():
    registry = ToolRegistry()
    def limited() -> str:
        return tool_error("rate_limited", "稍后再试", retryable=True, retry_after=2)
    registry.register(limited)
    result = asyncio.run(registry.acall("limited"))
    assert result.ok is False
    assert json.loads(result.error)["retry_after"] == 2


@pytest.mark.parametrize("exception,code", [(FileNotFoundError("missing"), "not_found"),
    (PermissionError("denied"), "permission_denied")])
def test_filesystem_errors_are_not_network_failures(exception, code):
    assert ToolRegistry._classify_error(exception) == (code, False)


def test_invalid_params_feedback_then_repair(tmp_path):
    seen = []
    agent = make_agent(tmp_path, [tc("parse_record", {"value": "bad"}),
        tc("parse_record", {"value": "good"}), "完成"], on_messages=lambda messages: seen.append(str(messages)))
    def parse_record(value: str) -> str:
        return tool_error("invalid_params", "value 必须为 good", retryable=True) if value == "bad" else "checked"
    agent.registry.register(parse_record)
    result = asyncio.run(agent.run("repair", "读取记录"))
    logs = agent.sessions["repair"].tool_calls_log
    assert logs[0]["recovery"]["action"] == "fix_parameters"
    assert logs[0]["progress"]["changed"] is False
    assert logs[1]["progress"]["changed"] is True
    assert any("fix_parameters" in messages and "value 必须为 good" in messages for messages in seen)
    assert result["execution"]["progress_events"] == 1


def test_repeated_results_trigger_strategy_change_without_stopping(tmp_path):
    seen = []
    agent = make_agent(tmp_path, [tc("lookup_record", {}), tc("lookup_record", {}), "已检查"],
                       on_messages=lambda messages: seen.append(str(messages)))
    def lookup_record() -> str:
        return "same record"
    agent.registry.register(lookup_record)
    result = asyncio.run(agent.run("stalled", "检查记录"))
    logs = agent.sessions["stalled"].tool_calls_log
    assert logs[0]["progress"]["changed"] is True
    assert logs[1]["progress"]["changed"] is False
    assert logs[1]["recovery"]["action"] == "switch_strategy"
    assert result["reply"] == "已检查"
    assert any("没有新的可验证信息" in messages for messages in seen)


def test_same_file_contents_are_not_new_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    path = tmp_path / "out.txt"
    path.write_text("same", encoding="utf-8")
    def write_result(path: str) -> str:
        (tmp_path / path).write_text("same", encoding="utf-8")
        return "saved"
    agent = make_agent(tmp_path, [tc("write_result", {"path": str(path)}), "完成"], hitl_mode="full")
    agent.registry.register(write_result)
    result = asyncio.run(agent.run("no-change", "写入结果"))
    assert agent.sessions["no-change"].tool_calls_log[0]["progress"]["changed"] is False, agent.sessions["no-change"].tool_calls_log[0]
    assert result["execution"]["progress_events"] == 0


def test_parallel_validation_checks_every_result(tmp_path):
    from tests.test_parallel_tools import make_multi_agent
    agent = make_multi_agent(tmp_path, [[tc("bad_result", {}), tc("good_result", {}, cid="good")], "部分完成"])
    def bad_result() -> str:
        return "bad"
    def good_result() -> str:
        return "good"
    agent.registry.register(bad_result)
    agent.registry.register(good_result)
    agent._verify_hooks["bad_result"] = lambda text: "缺少验收字段"
    result = asyncio.run(agent.run("parallel-acceptance", "处理两个结果"))
    assert result["execution"]["verification"]["status"] == "failed"
    assert "缺少验收字段" in agent.sessions["parallel-acceptance"].scratchpad["_verify_issue"]
    assert agent.sessions["parallel-acceptance"].scratchpad.get("_truncated") is True
    from app.memory import session_checkpoint
    assert session_checkpoint.get_store().get("parallel-acceptance").status == session_checkpoint.SessionStatus.INTERRUPTED


def test_unknown_acceptance_is_reported_honestly(tmp_path):
    agent = make_agent(tmp_path, [tc("read_record", {}), "完成"])
    def read_record() -> str:
        return "record"
    agent.registry.register(read_record)
    result = asyncio.run(agent.run("unconfigured", "读取记录"))
    assert result["execution"]["verification"]["status"] == "not_configured"
    assert result["execution"]["task_acceptance"]["status"] == "not_configured"


def test_parameter_precheck_failure_is_recorded_and_repaired(tmp_path):
    agent = make_agent(tmp_path, [tc("required_value", {}), tc("required_value", {"value": 4}), "完成"])
    def required_value(value: int) -> int:
        return value
    agent.registry.register(required_value)
    result = asyncio.run(agent.run("precheck", "读取值"))
    logs = agent.sessions["precheck"].tool_calls_log
    assert len(logs) == 2
    assert logs[0]["error_code"] == "invalid_params"
    assert logs[0]["recovery"]["action"] == "fix_parameters"
    assert result["execution"]["progress_events"] == 1


def test_read_timeout_and_uncertain_write_choose_different_recovery():
    from app.graph_runtime.recovery import recovery_for
    entry = {"name": "remote_operation", "error": tool_error("timeout", "deadline", retryable=True)}
    assert recovery_for({**entry, "read_only": True})["action"] == "retry_later"
    assert recovery_for({**entry, "read_only": False})["action"] == "inspect_state"
    entry["error"] = tool_error("permission_denied", "denied")
    assert recovery_for(entry)["action"] == "request_access"
    entry["error"] = tool_error("tool_error", "写入后异常")
    assert recovery_for({**entry, "outputs_after": {"result.txt": "digest"}})["action"] == "inspect_state"


def test_validator_crash_does_not_reexecute_tool(tmp_path):
    calls = []
    agent = make_agent(tmp_path, [tc("write_once", {}), "需要修复校验"])
    def write_once() -> str:
        calls.append("executed")
        return "written"
    def broken_check(text):
        raise ValueError("bad contract")
    agent.registry.register(write_once)
    agent._verify_hooks["write_once"] = broken_check
    result = asyncio.run(agent.run("broken-check", "执行并检查"))
    assert calls == ["executed"]
    assert result["execution"]["verification"]["status"] == "failed"
    assert "bad contract" in agent.sessions["broken-check"].scratchpad["_verify_issue"]


def test_result_changes_after_preview_are_progress(tmp_path):
    count = []
    agent = make_agent(tmp_path, [tc("changing_result", {}), tc("changing_result", {}), "完成"])
    def changing_result() -> str:
        count.append(1)
        return "x" * 1500 + str(len(count))
    agent.registry.register(changing_result)
    agent._tool_cache_ttl = 0
    agent._build_graph()
    asyncio.run(agent.run("full-fingerprint", "读取两次"))
    logs = agent.sessions["full-fingerprint"].tool_calls_log
    assert logs[0]["result_preview"] == logs[1]["result_preview"]
    assert all(item["progress"]["changed"] for item in logs)


def test_strategy_evidence_survives_sqlite_restore_and_resets_for_new_turn(tmp_path):
    from synapse_agent import SQLiteCheckpointSaver
    from app.graph_runtime.recovery import execution_summary
    agent = make_agent(tmp_path, [tc("stable_record", {}), "一", tc("stable_record", {}), "二"])
    def stable_record() -> str:
        return "record"
    agent.registry.register(stable_record)
    async def scenario():
        await agent.run("persisted-strategy", "第一次读取")
        state = agent.sessions["persisted-strategy"]
        await agent.saver.save(state.thread_id, state)
        restored = await SQLiteCheckpointSaver(agent.saver._db_path).load(state.thread_id)
        assert execution_summary(restored) == execution_summary(state)
        assert restored.tool_calls_log[0]["progress"]["changed"]
        second = await agent.run(state.thread_id, "第二次读取")
        assert second["execution"]["progress_events"] == 1
        assert second["execution"]["unchanged_results"] == 0
    asyncio.run(scenario())


def test_program_retry_does_not_clear_contract_failure_counts():
    from synapse_agent import SynapseState
    from app.graph_runtime.recovery import assess_batch
    state = SynapseState(thread_id="program-retry", scratchpad={
        "_program_current": "draft", "_verify_attempts": 2, "_verify_issue": "缺少标记"})
    state.tool_calls_log = [{"name": "draft_tool", "args": {}, "ok": True, "has_output": True}]
    assess_batch(state, 0)
    assert state.scratchpad["_verify_attempts"] == 2
    assert state.scratchpad["_verify_issue"] == "缺少标记"


def test_http_rate_limit_preserves_retry_after():
    from urllib.error import HTTPError
    registry = ToolRegistry()
    def remote_read() -> str:
        raise HTTPError("https://example.invalid", 429, "rate limited", {"Retry-After": "3"}, None)
    registry.register(remote_read, read_only=True)
    result = asyncio.run(registry.acall("remote_read"))
    assert result.ok is False
    failure = json.loads(result.error)
    assert failure["error_code"] == "rate_limited" and failure["retry_after"] == "3"


def test_successful_error_document_is_not_a_tool_failure():
    from synapse_agent.tools import parse_tool_error
    assert parse_tool_error({"error_code": 0, "message": "OK", "retryable": False}) is None
    assert parse_tool_error('{"message":"Error: documented example"}') is None


def test_reading_an_error_contract_example_remains_successful_data():
    registry = ToolRegistry()
    example = '{"error_code":"timeout","message":"示例","retryable":true}'
    def read_example() -> str:
        return example
    registry.register(read_example, read_only=True)
    result = asyncio.run(registry.acall("read_example"))
    assert result.ok and result.result == example


@pytest.mark.parametrize("status,delta", [("verified", 0.5), ("failed", -1.0)])
def test_program_acceptance_updates_status_and_memory_once(monkeypatch, status, delta):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from synapse_agent import SynapseState
    from app.agent_engine.program_mixin import ProgramMixin
    from app.memory import session_io
    from app.memory import session_checkpoint
    state = SynapseState(thread_id="accepted", scratchpad={"_program_artifact": {"id": "p"}})
    state.used_memories = [7]
    engine = SimpleNamespace(sessions={state.thread_id: state}, _memory=Mock())
    monkeypatch.setattr(session_io, "persist_session", lambda *args: None)
    checkpoint = Mock()
    completed = Mock()
    monkeypatch.setattr(session_checkpoint, "mark_interrupted", checkpoint)
    monkeypatch.setattr(session_checkpoint, "mark_completed", completed)
    info = {"status": status, "acceptance": {"passed": status == "verified", "details": []}}
    for _ in range(2):
        result = ProgramMixin._record_program_result(engine, state.thread_id, {}, info)
    engine._memory.feedback.assert_called_once_with(7, delta)
    assert result["execution"]["task_acceptance"]["status"] == ("passed" if status == "verified" else "failed")
    if status == "failed":
        assert state.error and state.scratchpad["_truncated"]
        checkpoint.assert_called_with(state.thread_id, state)
        completed.assert_not_called()
    else:
        completed.assert_called_with(state.thread_id, state)


def test_cancellation_marks_checkpoint_interrupted_and_unregisters_active_state(monkeypatch):
    from types import SimpleNamespace
    from synapse_agent import SynapseState
    from app.agent_engine.run_mixin import RunMixin
    from app.memory import session_checkpoint
    from app.memory import session_io
    state = SynapseState(thread_id="cancelled-strategy", scratchpad={"_execution_strategy": {"progress_events": 1}})
    session_checkpoint.register_active_session(state.thread_id, state)
    session_checkpoint.mark_running(state.thread_id, state)
    original = session_checkpoint.get_store().get(state.thread_id)
    original.summary = "保留原任务摘要"
    original.has_pending_effects = True
    session_checkpoint.get_store().upsert(original)
    monkeypatch.setattr(session_io, "persist_session", lambda *args: None)
    try:
        RunMixin._handle_cancelled(SimpleNamespace(), state, state.thread_id)
        checkpoint = session_checkpoint.get_store().get(state.thread_id)
        assert checkpoint.status == session_checkpoint.SessionStatus.INTERRUPTED
        assert checkpoint.summary == original.summary and checkpoint.has_pending_effects
        assert not session_checkpoint.is_session_active(state.thread_id)
        assert state.scratchpad["_execution_strategy"]["progress_events"] == 1
    finally:
        session_checkpoint.unregister_active_session(state.thread_id)


def test_failed_write_keeps_evidence_for_inspection_without_replaying(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    path = tmp_path / "partial.txt"
    calls = []
    def export_partial(path: str) -> str:
        calls.append(path)
        (tmp_path / path).write_text("partial", encoding="utf-8")
        return tool_error("timeout", "写入后的响应超时", retryable=True)
    agent = make_agent(tmp_path, [tc("export_partial", {"path": str(path)}), "需要核对现状"], hitl_mode="full")
    agent.registry.register(export_partial, read_only=False)
    asyncio.run(agent.run("partial-write", "导出文件"))
    entry = agent.sessions["partial-write"].tool_calls_log[0]
    assert calls == [str(path)]
    assert entry["recovery"]["action"] == "inspect_state"
    assert not entry["progress"]["changed"]
    assert entry["outputs_before"].get(str(path)) is None
    assert entry["outputs_after"].get(str(path)) is not None


def test_interrupted_write_records_pending_effect_before_side_effect(tmp_path, monkeypatch):
    from app.memory import session_checkpoint as checkpoints
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    target = tmp_path / "sent.txt"
    agent = make_agent(tmp_path, [tc("write_then_interrupt", {"path": str(target)})], hitl_mode="full")
    async def scenario():
        written = asyncio.Event()
        async def write_then_interrupt(path: str) -> str:
            cp = checkpoints.get_store().get("write-interrupted")
            assert cp and cp.has_pending_effects
            target.write_text("delivered", encoding="utf-8")
            written.set()
            await asyncio.Event().wait()
            return "finished"
        agent.registry.register(write_then_interrupt, read_only=False)
        running = asyncio.create_task(agent.run("write-interrupted", "写入产物"))
        await asyncio.wait_for(written.wait(), timeout=5)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        store = checkpoints.SessionCheckpointStore(str(tmp_path / "session_checkpoints.db"))
        cp = store.get("write-interrupted")
        assert target.read_text(encoding="utf-8") == "delivered"
        assert cp.status == checkpoints.SessionStatus.INTERRUPTED
        assert cp.has_pending_effects is True
        checkpoints.mark_running("write-interrupted", agent.sessions["write-interrupted"])
        assert store.get("write-interrupted").has_pending_effects is True
    asyncio.run(scenario())


def test_write_does_not_run_if_pending_effect_cannot_be_recorded(tmp_path, monkeypatch):
    from app.memory import session_checkpoint as checkpoints
    agent = make_agent(tmp_path, [tc("write_guarded", {}), "未执行"], hitl_mode="full")
    writes = []
    def write_guarded() -> str:
        writes.append("written")
        return "done"
    agent.registry.register(write_guarded, read_only=False)
    monkeypatch.setattr(checkpoints.get_store(), "mark_pending_effects", lambda _tid: (_ for _ in ()).throw(OSError("database unavailable")))
    asyncio.run(agent.run("guarded-write", "执行写入"))
    assert writes == []
    log = agent.sessions["guarded-write"].tool_calls_log
    assert log[0]["ok"] is False and log[0]["error_code"] == "checkpoint_unavailable"


def test_stale_running_checkpoint_cannot_clear_pending_write(tmp_path):
    from app.memory.session_checkpoint import SessionCheckpoint, SessionCheckpointStore
    store = SessionCheckpointStore(str(tmp_path / "effects.db"))
    stale = SessionCheckpoint(thread_id="race", summary="working")
    store.upsert(stale)
    store.mark_pending_effects("race")
    store.upsert(stale)
    assert store.get("race").has_pending_effects is True


def test_process_killed_after_write_retains_recovery_warning(tmp_path):
    import os
    import subprocess
    import sys
    import site
    import time
    from pathlib import Path
    from app.memory.session_checkpoint import SessionCheckpointStore
    marker = tmp_path / "crash-output.txt"
    store = SessionCheckpointStore(str(tmp_path / "session_checkpoints.db"))
    script = r'''
import asyncio, json, sys, site
from pathlib import Path
site.addsitedir(sys.argv[1])
from tests.test_memory import make_agent
from tests.test_agent_engine import tc
root = Path(sys.argv[2]); target = root / "crash-output.txt"
agent = make_agent(root, [tc("write_then_wait", {"path": str(target)})], hitl_mode="full")
async def write_then_wait(path: str) -> str:
    target.write_text("written once", encoding="utf-8")
    await asyncio.Event().wait()
    return "done"
agent.registry.register(write_then_wait, read_only=False)
asyncio.run(agent.run("crashed-writer", "写入"))
'''
    env = dict(os.environ)
    env["SA_WORKDIR"] = str(tmp_path)
    env["SA_SESSION_CHECKPOINTS_DB"] = str(tmp_path / "session_checkpoints.db")
    env["PYTHONIOENCODING"] = "utf-8"
    site_packages = next(path for path in site.getsitepackages() if Path(path).name == "site-packages" and Path(path).is_relative_to(Path(sys.prefix)))
    base_python = getattr(sys, "_base_executable", sys.executable)
    stderr_file = (tmp_path / "child-error.log").open("w", encoding="utf-8")
    proc = subprocess.Popen([base_python, "-c", script, site_packages, str(tmp_path)],
                            cwd=str(Path(__file__).resolve().parents[1]), env=env,
                            stdout=subprocess.DEVNULL, stderr=stderr_file,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        deadline = time.monotonic() + 25
        while not marker.exists() and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        stderr_file.flush()
        assert marker.exists(), f"子进程未写入产物，退出码 {proc.poll()}: {(tmp_path / 'child-error.log').read_text(encoding='utf-8', errors='replace')}"
        proc.kill(); proc.wait(timeout=5)
        assert store.get("crashed-writer").has_pending_effects is True
        assert store.mark_interrupted_all_running() == 1
        checkpoint = store.get("crashed-writer")
        assert checkpoint.status == "interrupted" and checkpoint.has_pending_effects is True
        assert marker.read_text(encoding="utf-8") == "written once"
        from types import SimpleNamespace
        from app.api.session_recovery import handle_recover_session
        response = asyncio.run(handle_recover_session(
            None, "crashed-writer", SimpleNamespace(running={}, user_id="local", user_role="admin")))
        assert json.loads(response.body)["data"]["needs_confirmation"] is True
        assert marker.read_text(encoding="utf-8") == "written once"
    finally:
        if proc.poll() is None:
            proc.kill(); proc.wait(timeout=5)
        stderr_file.close()


def test_tool_cancellation_does_not_become_normal_completion(tmp_path):
    from app.memory import session_checkpoint as checkpoints
    agent = make_agent(tmp_path, [tc("cancel_mid_write", {})], hitl_mode="full")
    async def cancel_mid_write() -> str:
        raise asyncio.CancelledError()
    agent.registry.register(cancel_mid_write, read_only=False)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(agent.run("tool-cancelled", "执行写入"))
    cp = checkpoints.get_store().get("tool-cancelled")
    assert cp.status == checkpoints.SessionStatus.INTERRUPTED and cp.has_pending_effects


def test_pending_write_can_create_recovery_record_for_direct_graph(tmp_path):
    from app.memory.session_checkpoint import SessionCheckpointStore
    store = SessionCheckpointStore(str(tmp_path / "direct.db"))
    store.mark_pending_effects("direct-graph")
    cp = store.get("direct-graph")
    assert cp.status == "running" and cp.has_pending_effects


def test_pending_write_reopens_completed_recovery_record(tmp_path):
    from app.memory.session_checkpoint import SessionCheckpoint, SessionCheckpointStore
    store = SessionCheckpointStore(str(tmp_path / "direct.db"))
    store.upsert(SessionCheckpoint(thread_id="direct-graph", status="completed"))
    store.mark_pending_effects("direct-graph")
    cp = store.get("direct-graph")
    assert cp.status == "running" and cp.has_pending_effects
