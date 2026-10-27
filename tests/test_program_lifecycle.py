"""Business acceptance and the completed-task → reusable-program lifecycle."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.program.schema import ProgramArtifact, evaluate_condition
from app.program.runner import ProgramRunner
from app.program.router import ProgramRouter


def artifact(**changes):
    data = {"id": "report", "nodes": [{"id": "done", "kind": "answer", "template": "done"}]}
    data.update(changes)
    return ProgramArtifact.model_validate(data)


def test_unknown_contract_is_rejected():
    assert evaluate_condition('{"type":"typo"}', "anything")[0] is False


def test_acceptance_requires_n_consecutive_passes(monkeypatch):
    import app.program.runner as module
    command = Mock(side_effect=[SimpleNamespace(exit_code=0, output="", error="", is_timeout=False),
                                SimpleNamespace(exit_code=1, output="", error="failed", is_timeout=False)])
    monkeypatch.setattr(module, "run_command", command)
    report = ProgramRunner(artifact(acceptance={"tests": ["fixture-check"], "pass_n": 3})).accept()
    assert report["passed"] is False
    assert command.call_count == 2
    assert report["passed_rounds"] == 1


def test_artifact_acceptance_checks_actual_file(tmp_path):
    from app.program.lifecycle import file_digest
    output = tmp_path / "report.json"
    output.write_text('{"count": 2}', encoding="utf-8")
    art = artifact(acceptance={"artifacts": [{"path": str(output), "sha256": file_digest(output)}]})
    assert ProgramRunner(art).accept()["passed"] is True
    output.write_text('{"count": 99}', encoding="utf-8")
    assert ProgramRunner(art).accept()["passed"] is False
    output.unlink()
    assert ProgramRunner(art).accept()["passed"] is False


@pytest.mark.parametrize("message", ["不要统计文件了，请解释统计方法", "Explain file counts", "不要生成报告"])
def test_consultation_does_not_route(message):
    program = artifact(match={"keywords": ["统计", "counts", "报告"]})
    assert ProgramRouter.match(message, [program]) is None


def test_saved_program_matches_exact_task_scope():
    program = artifact(match={"exact": "统计 input 目录并生成报告"})
    assert ProgramRouter.match("统计 input 目录并生成报告", [program]) == "report"
    assert ProgramRouter.match("统计 other 目录并生成报告", [program]) is None


def test_exact_scope_preserves_path_case_spaces_and_original_constraints():
    task = "不要改动输入，统计 Input  Files 目录并生成报告"
    program = artifact(match={"exact": task})
    assert ProgramRouter.match(task, [program]) == "report"
    assert ProgramRouter.match(task.replace("Input", "input"), [program]) is None
    assert ProgramRouter.match(task.replace("  ", " "), [program]) is None


@pytest.mark.parametrize("pass_n", [0, -1])
def test_invalid_pass_count_is_rejected(pass_n):
    with pytest.raises(ValueError):
        artifact(acceptance={"pass_n": pass_n})


def build_task_engine(tmp_path, monkeypatch):
    from app.agent_engine import ToolAgent
    from app.memory_store import MemoryStore
    from synapse_agent import BaseLLMAdapter, LLMResult
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    monkeypatch.setenv("SA_PROGRAMS_DIR", str(tmp_path / "programs"))
    monkeypatch.setenv("SA_ARTIFACT_DB", str(tmp_path / "programs.db"))
    source, output = tmp_path / "input.txt", tmp_path / "report.json"
    source.write_text("alpha\nbeta\n", encoding="utf-8")
    calls = []

    class Script(BaseLLMAdapter):
        model = "fixture"
        index = 0
        async def chat(self, messages, **kwargs):
            step = self.index % 3
            self.index += 1
            if step == 2:
                return LLMResult(content="报告已生成，请检查实际文件。", model=self.model)
            name, args = (("read_file", {"path": str(source)}) if step == 0 else
                          ("write_report", {"source": str(source), "output_path": str(output)}))
            return LLMResult(content="", model=self.model, tool_calls=[{
                "id": f"call-{self.index}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}])

    adapter = Script()
    engine = ToolAgent(llm_adapter=adapter, model="fixture", api_key="test", echo=False,
                       memory=MemoryStore(tmp_path / "memory.db"), hitl_mode="full",
                       enable_planning=False, enable_verification=False)
    engine.registry.unregister("read_file")
    @engine.registry.tool
    def read_file(path: str) -> str:
        return Path(path).read_text(encoding="utf-8")
    @engine.registry.tool
    def write_report(source: str, output_path: str) -> dict:
        calls.append(output_path)
        data = {"count": len(Path(source).read_text(encoding="utf-8").splitlines())}
        Path(output_path).write_text(json.dumps(data), encoding="utf-8")
        return {"output_path": output_path}
    engine._maybe_distill_conversation = AsyncMock()
    engine.enable_program_routing = True
    engine.enable_auto_compile = True
    engine._build_graph()
    return engine, adapter, calls, source, output


async def finish(engine):
    if engine._bg_tasks:
        await asyncio.gather(*list(engine._bg_tasks), return_exceptions=True)
    engine.saver.close()


def test_complete_inspect_save_reuse_and_input_invalidation(tmp_path, monkeypatch):
    engine, adapter, calls, source, output = build_task_engine(tmp_path, monkeypatch)
    task = "统计 input.txt 的行数并生成 report.json 报告"
    engine.produce_and_run = AsyncMock()
    async def scenario():
        first = await engine.run("lifecycle", task)
        assert not first.get("error"), first
        assert json.loads(output.read_text()) == {"count": 2}
        engine.produce_and_run.assert_not_awaited()
        view = await engine.program_session("lifecycle")
        assert view["can_save"], view
        assert len(view["artifacts"]) == 1
        selected = next(a for a in view["artifacts"] if a["path"] == str(output))
        saved = await engine.save_session_program("lifecycle", [str(output)], {str(output): selected["sha256"]})
        assert len(calls) == 1  # Saving never replays a write.
        assert engine._route_program(task) == saved["id"]
        output.unlink()
        reused = await engine.run("reused", task)
        assert reused["program"]["status"] == "verified", reused
        assert reused["execution"]["task_acceptance"]["status"] == "passed"
        assert json.loads(output.read_text()) == {"count": 2}
        assert adapter.index == 3
        assert len(calls) == 2
        source.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
        fallback = await engine.run("changed", task)
        assert fallback["program"]["status"] == "invalidated", fallback
        assert fallback["program"]["fallback"]
        assert json.loads(output.read_text()) == {"count": 3}
        assert engine._route_program(task) is None
        assert engine._programs[saved["id"]].provenance.invalid_reason
        await finish(engine)
    asyncio.run(scenario())


def test_execution_success_alone_does_not_enable_routing(tmp_path, monkeypatch):
    engine, *_ = build_task_engine(tmp_path, monkeypatch)
    unchecked = artifact(match={"keywords": ["report"]}, provenance={"run_verified": True})
    engine.register_program(unchecked, verified_ok=True)
    assert engine._route_program("report") is None
    asyncio.run(finish(engine))


def test_save_rejects_artifact_changed_after_inspection(tmp_path, monkeypatch):
    engine, _, calls, _, output = build_task_engine(tmp_path, monkeypatch)
    async def scenario():
        await engine.run("task", "统计 input.txt 的行数并生成 report.json")
        view = await engine.program_session("task")
        expected = {a["path"]: a["sha256"] for a in view["artifacts"]}
        output.write_text("wrong", encoding="utf-8")
        with pytest.raises(ValueError, match="变化"):
            await engine.save_session_program("task", [str(output)], expected)
        assert not engine._programs
        assert len(calls) == 1
        await finish(engine)
    asyncio.run(scenario())


def test_durable_connections_close_at_operation_boundary(tmp_path):
    import sqlite3
    from app.durable_execution.task_manager import TaskManager
    manager = TaskManager(str(tmp_path / "durable.db"))
    with manager._get_conn() as connection:
        assert connection.execute("SELECT 1").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_checkpoint_recovery_only_appears_for_current_interrupted_task(tmp_path, monkeypatch):
    from app import session_checkpoint as checkpoint
    engine, *_ = build_task_engine(tmp_path, monkeypatch)
    checkpoint.get_store().upsert(checkpoint.SessionCheckpoint(
        thread_id="interrupted", status=checkpoint.SessionStatus.INTERRUPTED, summary="unfinished"))
    async def scenario():
        assert (await engine.program_session("other"))["recovery"] is None
        assert (await engine.program_session("interrupted"))["recovery"]["summary"] == "unfinished"
        await finish(engine)
    asyncio.run(scenario())


def test_explicitly_read_input_outside_workdir_is_still_tracked(tmp_path):
    from app.program.lifecycle import capture_environment, environment_change
    from synapse_agent import ToolRegistry
    root = tmp_path / "workspace"
    root.mkdir()
    source = tmp_path / "external.txt"
    source.write_text("first", encoding="utf-8")
    registry = ToolRegistry()
    @registry.tool
    def read_file(path: str) -> str:
        return Path(path).read_text(encoding="utf-8")
    environment = capture_environment(registry, [{"name": "read_file", "args": {"path": str(source)}}], root, [])
    art = artifact(provenance={"environment": environment})
    assert environment_change(art, registry, root) is None
    source.write_text("changed", encoding="utf-8")
    assert "输入已变化" in environment_change(art, registry, root)


def test_post_run_acceptance_failure_does_not_replay_writes(tmp_path, monkeypatch):
    from app.program.runner import ProgramRunner
    engine, _, calls, _, output = build_task_engine(tmp_path, monkeypatch)
    task = "统计 input.txt 的行数并生成 report.json"
    async def scenario():
        await engine.run("task", task)
        saved = await engine.save_session_program("task", [str(output)])
        monkeypatch.setattr(ProgramRunner, "accept", lambda self: {"passed": False, "details": []})
        result = await engine.run("reuse", task)
        assert result["program"]["status"] == "failed"
        assert result["execution"]["task_acceptance"]["status"] == "failed"
        assert result["error"]
        assert len(calls) == 2
        assert engine._route_program(task) is None
        assert engine._programs[saved["id"]].provenance.invalid_reason
        await finish(engine)
    asyncio.run(scenario())


def test_new_version_survives_old_version_deprecation_and_reload(tmp_path, monkeypatch):
    engine, _, _, _, output = build_task_engine(tmp_path, monkeypatch)
    task = "统计 input.txt 的行数并生成 report.json"
    async def scenario():
        await engine.run("task", task)
        first = await engine.save_session_program("task", [str(output)])
        engine.set_program_enabled(first["id"], False)
        second = await engine.save_session_program("task", [str(output)])
        assert second["id"] == first["id"] and second["version"] == 2
        engine._programs.clear()
        engine._routable_programs.clear()
        assert engine.scan_programs_dir() == 1
        assert engine._route_program(task) == first["id"]
        await finish(engine)
    asyncio.run(scenario())


def test_inspection_and_saving_api_use_actual_files_and_enforce_role(tmp_path, monkeypatch):
    from app import api_chat
    from tests.test_backend_followup import request
    engine, _, calls, _, output = build_task_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)
    context = SimpleNamespace(agent=engine, ensure_agent=lambda: "", user_role="admin", running={})
    async def post(body):
        return await api_chat.handle_program_post(request(body, "/api/program"), context)
    async def scenario():
        await engine.run("task", "统计 input.txt 的行数并生成 report.json")
        inspected = await post({"action": "inspect_artifact", "thread_id": "task", "path": str(output)})
        assert inspected.status_code == 200
        data = json.loads(inspected.body)["data"]
        assert json.loads(data["content"]) == {"count": 2}
        denied = await post({"action": "inspect_artifact", "thread_id": "task", "path": str(tmp_path / "memory.db")})
        assert denied.status_code == 404
        invalid = await post({"action": "inspect_artifact", "thread_id": "task", "path": []})
        assert invalid.status_code == 400
        body = {"action": "save_session", "thread_id": "task", "artifact_paths": [str(output)],
                "expected_sha256": {str(output): data["sha256"]}}
        context.user_role = "restricted"
        assert (await post(body)).status_code == 403
        assert not engine._programs
        context.user_role = "admin"
        assert (await post(body)).status_code == 200
        assert len(calls) == 1
        await finish(engine)
    asyncio.run(scenario())


def test_quality_report_keeps_unknown_cost_and_empty_rates_explicit():
    from scripts.run_golden import summarize
    empty = summarize([])
    assert empty["success_rate"] is None
    assert empty["misroute_rate"] is None
    assert empty["currency_cost"] is None
    result = summarize([{"runs": [{"passed": True, "total_tokens": 5}, {"passed": False, "total_tokens": 9}],
                         "routes": [{"expected": None, "actual": "wrong"}],
                         "recovery_ok": False, "invalidation_ok": True}])
    assert result["success_rate"] == 0.5
    assert result["misroute_rate"] == 1
    assert result["recovery_success_rate"] == 0
    assert result["total_tokens"] == 14


def test_reading_an_existing_file_does_not_claim_it_as_a_deliverable(tmp_path):
    from app.program.lifecycle import output_paths
    path = tmp_path / "existing.txt"
    path.write_text("existing", encoding="utf-8")
    assert output_paths("search_files", {"path": str(path)}, str(path), tmp_path) == []
    assert output_paths("write_file", {"path": str(path)}, {"path": str(path)}, tmp_path) == [str(path)]
