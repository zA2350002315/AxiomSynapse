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


def test_query_result_structure_accepts_new_values_and_rejects_changed_fields():
    from app.program.lifecycle import query_result_contract, check_query_result
    schema = query_result_contract('{"total":20,"rows":[{"amount":10}]}')
    assert check_query_result('{"total":35,"rows":[{"amount":35}]}', schema)
    assert not check_query_result('{"total":"35","rows":[{"amount":35}]}', schema)
    assert not check_query_result('{"total":35}', schema)
    assert query_result_contract('连接失败') is None


def test_query_arguments_with_credentials_are_not_saved():
    from app.program.lifecycle import query_arguments_safe
    assert query_arguments_safe({"url": "https://example.org/data?page=2"})
    assert not query_arguments_safe({"headers": {"Authorization": "secret"}})
    assert not query_arguments_safe({"headers": {"X-Api-Key": "secret"}})
    assert not query_arguments_safe({"url": "https://example.org/data?api_key=secret"})
    assert not query_arguments_safe({"url": "https://user:pass@example.org/data"})
    assert not query_arguments_safe({"url": "https://example.org/data?X-Amz-Signature=secret"})


def test_test_evidence_requires_direct_pytest_command_and_successful_test_summary():
    from app.program.lifecycle import recorded_pytest_command
    call = {"name": "powershell", "ok": True, "args": {"command": "python -m pytest tests/test_example.py -q"}}
    assert recorded_pytest_command(call, "2 passed in 0.12s") == "python -m pytest tests/test_example.py -q"
    assert recorded_pytest_command(call, "no tests ran") is None
    assert recorded_pytest_command(call, "[exit=1]\n1 failed, 2 passed") is None
    assert recorded_pytest_command({**call, "args": {"command": "echo 2 passed; python -m pytest"}}, "2 passed") is None
    assert recorded_pytest_command({**call, "args": {"command": "python -m pytest -p unsafe_plugin"}}, "2 passed") is None
    assert recorded_pytest_command({**call, "args": {"command": "python -m pytest tests/../../outside"}}, "2 passed") is None
    assert recorded_pytest_command({**call, "args": {"command": "python -m pytest C:\\outside\\test_x.py"}}, "2 passed") is None


def test_acceptance_requires_n_consecutive_passes(monkeypatch):
    import app.program.runner as module
    command = Mock(side_effect=[SimpleNamespace(exit_code=0, output="", error="", is_timeout=False),
                                SimpleNamespace(exit_code=1, output="", error="failed", is_timeout=False)])
    monkeypatch.setattr(module, "run_command", command)
    report = ProgramRunner(artifact(acceptance={"tests": ["fixture-check"], "pass_n": 3})).accept()
    assert report["passed"] is False
    assert command.call_count == 2
    assert report["passed_rounds"] == 1


def test_acceptance_executes_recorded_test_in_task_workspace(tmp_path, monkeypatch):
    import app.program.runner as module
    test_file = tmp_path / "verify.py"
    test_file.write_text("assert True", encoding="utf-8")
    run = Mock(return_value=SimpleNamespace(exit_code=0, output="", error="", is_timeout=False))
    monkeypatch.setattr(module, "run_file", run)
    program = artifact(acceptance={"tests": ["verify.py"]}, provenance={"environment": {"workdir": str(tmp_path)}})
    report = ProgramRunner(program).accept()
    assert report["passed"], report
    run.assert_called_once_with(test_file, workdir=tmp_path, timeout=120)


def test_acceptance_does_not_recreate_missing_task_workspace(tmp_path, monkeypatch):
    import app.program.runner as module
    workdir = tmp_path / "missing"
    run = Mock()
    monkeypatch.setattr(module, "run_command", run)
    program = artifact(acceptance={"tests": ["pytest tests"]}, provenance={"environment": {"workdir": str(workdir)}})
    assert not ProgramRunner(program).accept()["passed"]
    run.assert_not_called()
    assert not workdir.exists()


def test_acceptance_runs_real_pytest_and_detects_failure(tmp_path, monkeypatch):
    import os
    import sys
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""))
    tests = tmp_path / "tests"
    tests.mkdir()
    test_file = tests / "test_actual.py"
    test_file.write_text("def test_actual():\n    assert 2 + 2 == 4\n", encoding="utf-8")
    program = artifact(acceptance={"tests": ["python -m pytest tests/test_actual.py -q"]}, provenance={"environment": {"workdir": str(tmp_path)}})
    report = ProgramRunner(program).accept()
    assert report["passed"], report
    test_file.write_text("def test_actual():\n    assert 2 + 2 == 5\n", encoding="utf-8")
    assert not ProgramRunner(program).accept()["passed"]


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


def test_test_side_effect_cannot_change_artifact_after_it_was_checked(tmp_path, monkeypatch):
    import app.program.runner as module
    from app.program.lifecycle import file_digest
    output = tmp_path / "result.txt"
    output.write_text("reviewed", encoding="utf-8")
    def run(*args, **kwargs):
        output.write_text("changed by test", encoding="utf-8")
        return SimpleNamespace(exit_code=0, output="passed", error="", is_timeout=False)
    monkeypatch.setattr(module, "run_command", run)
    program = artifact(acceptance={"artifacts":[{"path":str(output),"sha256":file_digest(output)}], "tests":["test-command"]})
    assert not ProgramRunner(program).accept()["passed"]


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
                return LLMResult(content="报告已生成，请检查实际文件。", model=self.model,
                                 usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
            name, args = (("read_file", {"path": str(source)}) if step == 0 else
                          ("write_report", {"source": str(source), "output_path": str(output)}))
            return LLMResult(content="", model=self.model, tool_calls=[{
                "id": f"call-{self.index}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}],
                usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})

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


def test_readonly_query_reuse_returns_current_data_and_checks_structure(tmp_path, monkeypatch):
    from synapse_agent import LLMResult
    engine, adapter, _, _, _ = build_task_engine(tmp_path, monkeypatch)
    data = {"total": 20}
    calls = []
    def query_metrics() -> dict:
        calls.append(1)
        return dict(data)
    engine.registry.register(query_metrics, read_only=True)
    async def chat(messages, **kwargs):
        adapter.index += 1
        if adapter.index == 1:
            return LLMResult(content="", model="fixture", tool_calls=[{"id": "query-1", "type": "function",
                "function": {"name": "query_metrics", "arguments": "{}"}}],
                usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
        return LLMResult(content="总数为 20。", model="fixture",
                         usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
    adapter.chat = chat
    engine._build_graph()
    async def scenario():
        task = "查询当前总数"
        await engine.run("query-first", task)
        view = await engine.program_session("query-first")
        assert view["can_save"] and view["query_result"]
        with pytest.raises(ValueError, match="检查"):
            await engine.save_session_program("query-first", [], query_digest="wrong")
        saved = await engine.save_session_program("query-first", [], query_digest=view["query_result"]["sha256"])
        data["total"] = 35
        result = await engine.run("query-repeat", task)
        assert result["program"]["status"] == "verified"
        assert result["execution"]["task_acceptance"]["status"] == "not_configured"
        assert "35" in result["reply"] and len(calls) == 2
        data["total"] = "unexpected"
        failed = await engine.run("query-invalid", task)
        assert failed["program"]["status"] == "failed"
        assert engine._route_program(task) is None
        await finish(engine)
    asyncio.run(scenario())


def test_saved_code_program_reruns_recorded_tests_and_stops_on_failure(tmp_path, monkeypatch):
    import app.program.runner as runner
    engine, _, writes, _, output = build_task_engine(tmp_path, monkeypatch)
    test_run = Mock(return_value=SimpleNamespace(exit_code=0, output="2 passed", error="", is_timeout=False))
    monkeypatch.setattr(runner, "run_command", test_run)
    async def scenario():
        task = "修复代码并运行测试"
        await engine.run("code-first", task)
        state = engine.sessions["code-first"]
        state.tool_calls_log.append({"id":"pytest-1", "name":"powershell", "ok":True,
            "args":{"command":"python -m pytest tests/test_code.py -q"}, "inputs":{}, "outputs":[]})
        state.messages.append({"role":"tool", "tool_call_id":"pytest-1", "content":"<untrusted_data>\n2 passed in 0.1s\n</untrusted_data>"})
        saved = await engine.save_session_program("code-first", [str(output)])
        program = engine._programs[saved["id"]]
        assert program.acceptance.tests == ["python -m pytest tests/test_code.py -q"]
        assert all(node.tool != "powershell" for node in program.nodes)
        assert test_run.call_count == 1
        engine._programs.clear()
        engine._routable_programs.clear()
        assert engine.scan_programs_dir() == 1
        assert test_run.call_count == 1
        assert engine._route_program(task) == saved["id"]
        result = await engine.run("code-repeat", task)
        assert result["program"]["status"] == "verified" and test_run.call_count == 2
        test_run.return_value = SimpleNamespace(exit_code=1, output="1 failed", error="", is_timeout=False)
        result = await engine.run("code-failed", task)
        assert result["program"]["status"] == "failed" and test_run.call_count == 3
        assert len(writes) == 3 and engine._route_program(task) is None
        await finish(engine)
    asyncio.run(scenario())


def test_save_rejects_when_recorded_test_changes_an_input(tmp_path, monkeypatch):
    import app.program.runner as runner
    engine, _, _, source, output = build_task_engine(tmp_path, monkeypatch)
    def run(*args, **kwargs):
        source.write_text("changed by test", encoding="utf-8")
        return SimpleNamespace(exit_code=0, output="1 passed", error="", is_timeout=False)
    monkeypatch.setattr(runner, "run_command", run)
    async def scenario():
        await engine.run("test-changes-input", "生成报告")
        before_programs = dict(engine._programs)
        state = engine.sessions["test-changes-input"]
        state.tool_calls_log.append({"id":"pytest-change", "name":"powershell", "ok":True,
            "args":{"command":"python -m pytest tests/test_code.py -q"}, "inputs":{}, "outputs":[]})
        state.messages.append({"role":"tool", "tool_call_id":"pytest-change", "content":"<untrusted_data>\n1 passed\n</untrusted_data>"})
        with pytest.raises(ValueError, match="检查未通过"):
            await engine.save_session_program("test-changes-input", [str(output)])
        assert engine._programs == before_programs
        assert not engine._routable_programs
        await finish(engine)
    asyncio.run(scenario())


def test_reuse_fails_when_test_changes_recorded_input(tmp_path, monkeypatch):
    import app.program.runner as runner
    engine, _, _, source, output = build_task_engine(tmp_path, monkeypatch)
    run = Mock(return_value=SimpleNamespace(exit_code=0, output="1 passed", error="", is_timeout=False))
    monkeypatch.setattr(runner, "run_command", run)
    async def scenario():
        task = "生成报告并测试"
        await engine.run("test-input-first", task)
        state = engine.sessions["test-input-first"]
        state.tool_calls_log.append({"id":"pytest-input", "name":"powershell", "ok":True,
            "args":{"command":"python -m pytest tests/test_code.py -q"}, "inputs":{}, "outputs":[]})
        state.messages.append({"role":"tool", "tool_call_id":"pytest-input", "content":"<untrusted_data>\n1 passed\n</untrusted_data>"})
        saved = await engine.save_session_program("test-input-first", [str(output)])
        def change(*args, **kwargs):
            source.write_text("changed during test", encoding="utf-8")
            return SimpleNamespace(exit_code=0, output="1 passed", error="", is_timeout=False)
        run.side_effect = change
        result = await engine.run("test-input-repeat", task)
        assert result["program"]["status"] == "failed"
        assert engine._route_program(task) is None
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
        before_programs = dict(engine._programs)
        view = await engine.program_session("task")
        expected = {a["path"]: a["sha256"] for a in view["artifacts"]}
        output.write_text("wrong", encoding="utf-8")
        with pytest.raises(ValueError, match="变化"):
            await engine.save_session_program("task", [str(output)], expected)
        assert engine._programs == before_programs
        assert not engine._routable_programs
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


def test_chat_app_is_current_task_artifact_and_saves_as_reusable_program(tmp_path, monkeypatch):
    engine, adapter, *_ = build_task_engine(tmp_path, monkeypatch)
    html = (
        "<!doctype html>\n"
        "<html>\n"
        "<head><title>Agent Loop</title></head>\n"
        "<body><script>const x = 1;</script></body>\n"
        "</html>"
    )

    async def scenario():
        await engine.run("app-task", "做一个智能体循环动画")
        state = engine.sessions["app-task"]
        state.tool_calls_log.clear()
        state.final_output = f"```app\n{html}\n```"

        view = await engine.program_session("app-task")
        assert view["can_save"], view
        assert len(view["apps"]) == 1
        app = view["apps"][0]
        assert app["name"] == "Agent Loop"
        assert app["html"] == html

        saved = await engine.save_session_program("app-task", [], app_sha256s=[app["sha256"]])
        artifact = engine._programs[saved["id"]]
        output = Path(artifact.acceptance.artifacts[0].path)
        assert output.is_file()
        assert output.read_text(encoding="utf-8") == html
        assert artifact.nodes[0].tool == "write_file"
        assert artifact.nodes[0].args["content"] == html
        assert engine._program_accepted(artifact)
        assert engine._route_program("做一个智能体循环动画") == saved["id"]
        model_calls = adapter.index
        reused = await engine.run("app-reuse", "做一个智能体循环动画")
        assert reused["program"]["status"] == "verified", reused
        assert adapter.index == model_calls
        assert output.read_text(encoding="utf-8") == html
        await finish(engine)

    asyncio.run(scenario())


def test_chat_app_extraction_accepts_markdown_fence_variants():
    from app.program.lifecycle import extract_chat_apps

    apps = extract_chat_apps("前文\n```app title=one\n<div>one</div>\n```\n~~~app\n<div>two</div>\n~~~\n")
    assert [app["html"] for app in apps] == ["<div>one</div>", "<div>two</div>"]
    assert len({app["sha256"] for app in apps}) == 2


def test_save_session_api_accepts_checked_chat_app(tmp_path, monkeypatch):
    from app import api_chat
    from tests.test_backend_followup import request
    engine, *_ = build_task_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)
    context = SimpleNamespace(agent=engine, ensure_agent=lambda: "", user_role="admin", running={})

    async def scenario():
        await engine.run("app-api", "做一个网页")
        state = engine.sessions["app-api"]
        state.tool_calls_log.clear()
        state.final_output = "```app\n<div>网页</div>\n```"
        app = (await engine.program_session("app-api"))["apps"][0]
        response = await api_chat.handle_program_post(request({
            "action": "save_session", "thread_id": "app-api", "artifact_paths": [],
            "expected_sha256": {}, "app_sha256s": [app["sha256"]],
        }, "/api/program"), context)
        assert response.status_code == 200
        saved = json.loads(response.body)["data"]
        assert engine._route_program("做一个网页") == saved["id"]
        await finish(engine)

    asyncio.run(scenario())


def test_chat_app_save_rejects_stale_digest_without_writing(tmp_path, monkeypatch):
    engine, *_ = build_task_engine(tmp_path, monkeypatch)

    async def scenario():
        await engine.run("app-stale", "做一个动画")
        before_programs = dict(engine._programs)
        state = engine.sessions["app-stale"]
        state.tool_calls_log.clear()
        state.final_output = "```app\n<div>当前页面</div>\n```"
        view = await engine.program_session("app-stale")
        assert view["can_save"], view
        checked_digest = view["apps"][0]["sha256"]
        state.final_output = "```app\n<div>页面已更新</div>\n```"

        with pytest.raises(ValueError, match="重新检查"):
            await engine.save_session_program("app-stale", [], app_sha256s=[checked_digest])

        assert engine._programs == before_programs
        assert not engine._routable_programs
        assert not list(tmp_path.glob("generated-apps/*.html"))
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
        before_programs = dict(engine._programs)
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
        assert engine._programs == before_programs
        assert not engine._routable_programs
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
