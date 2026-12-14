"""A stable program consumes new inputs and returns evidence to the main loop."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.program.schema import ProgramArtifact
from app.services.structured import ToolContext
from tests.test_program_lifecycle import build_task_engine, finish


def test_binding_preserves_types_templates_and_registered_version():
    art = ProgramArtifact.model_validate({
        "id": "query", "input_schema": {"type": "object", "properties": {
            "limit": {"type": "integer"}, "query": {"type": "string"}},
            "required": ["limit", "query"], "additionalProperties": False},
        "nodes": [{"id": "a", "kind": "tool", "tool": "search", "args": {
            "limit": "{{inputs.limit}}", "query": "find {{inputs.query}}", "previous": "{{other.output}}"}}]})
    bound = art.bind_inputs({"limit": 2, "query": "new"})
    assert bound.nodes[0].args == {"limit": 2, "query": "find new", "previous": "{{other.output}}"}
    assert art.nodes[0].args["limit"] == "{{inputs.limit}}"
    for inputs in ({}, {"limit": True, "query": "x"}, {"limit": 2, "query": "x", "extra": 1}):
        with pytest.raises(ValueError):
            art.bind_inputs(inputs)


def test_saved_query_can_run_new_parameters_without_changing_version(tmp_path, monkeypatch):
    from synapse_agent import LLMResult
    engine, adapter, _, _, _ = build_task_engine(tmp_path, monkeypatch)
    calls = []
    def lookup(city: str, limit: int = 1) -> str:
        calls.append((city, limit))
        return json.dumps({"city": city, "count": "invalid" if city == "invalid" else limit}, ensure_ascii=False)
    engine.registry.register(lookup, read_only=True)
    async def chat(messages, **kwargs):
        adapter.index += 1
        if adapter.index == 1:
            return LLMResult(content="", model="fixture", tool_calls=[{"id": "first", "type": "function",
                "function": {"name": "lookup", "arguments": '{"city":"杭州","limit":1}'}}],
                usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
        return LLMResult(content="查询完成", model="fixture",
                         usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
    adapter.chat = chat
    engine._build_graph()
    async def scenario():
        try:
            await engine.run("first", "杭州的情况")
            view = await engine.program_session("first")
            saved = await engine.save_session_program("first", [], query_digest=view["query_result"]["sha256"])
            pid = saved["id"]
            snapshot = engine._programs[pid].model_dump()
            assert snapshot["input_schema"]["required"] == ["city", "limit"]
            assert engine._route_program("杭州的情况") is None
            failed = await engine.run_program(pid, "missing", "换个城市", arguments={"limit": 2})
            assert failed["error"] and len(calls) == 1
            assert pid in engine._routable_programs
            result = await engine.run_program(pid, "second", "看看上海", arguments={"city": "上海", "limit": 2})
            assert result["program"]["status"] == "verified", result
            assert "上海" in result["reply"] and calls == [("杭州", 1), ("上海", 2)]
            assert engine._programs[pid].model_dump() == snapshot
            assert engine.sessions["second"].scratchpad["_program_artifact"]["nodes"][0]["args"]["city"] == "上海"
            assert engine.registry.get("program_call").read_only is False
            assert engine.registry.get("program_call").parameters["properties"]["arguments"]["type"] == "object"
            # Main-loop tool dispatch, not just calling run_program directly.
            async def reuse(messages, **kwargs):
                assert engine._thread_id_ctx.get() == "main"
                tools = [m for m in messages if m.get("role") == "tool"]
                if not tools:
                    directory = next(str(m.get("content")) for m in messages
                                     if m["role"] == "system" and pid in str(m.get("content")))
                    assert '"input_schema"' in directory and '"type": "integer"' in directory
                    assert "目录信息足够时直接用 program_call" in directory
                    return LLMResult(content="", model="fixture", tool_calls=[{"id": "reuse", "type": "function",
                        "function": {"name": "program_call", "arguments": json.dumps({
                            "program_id": pid, "input": "看看北京", "arguments": {"city": "北京", "limit": 3}})}}],
                        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
                assert "北京" in tools[-1]["content"]
                return LLMResult(content="北京结果已检查", model="fixture",
                                 usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
            adapter.chat = reuse
            result = await engine.run("main", "换个地方，看看北京")
            assert result["reply"] == "北京结果已检查", result
            assert calls[-1] == ("北京", 3)
            assert not any(call.get("name") == "program_inspect"
                           for call in engine.sessions["main"].tool_calls_log)
            failed = await engine.run_program(pid, "bad-result", "query", arguments={"city": "invalid", "limit": 3})
            assert failed["program"]["status"] == "failed"
            assert pid in engine._routable_programs
            good = await engine.run_program(pid, "good-result", "query", arguments={"city": "北京", "limit": 4})
            assert good["program"]["status"] == "verified"
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_branch_and_nested_programs_do_not_deadlock(tmp_path, monkeypatch):
    engine, _, _, _, _ = build_task_engine(tmp_path, monkeypatch)
    branch = ProgramArtifact.model_validate({"id": "choice", "input_schema": {"type": "object",
        "properties": {"count": {"type": "integer"}}, "required": ["count"]},
        "nodes": [{"id": "start", "kind": "start"}, {"id": "choose", "kind": "branch",
                   "cases": [{"id": "large", "conditions": [{"left": "{{inputs.count}}", "op": "gt", "right": 2}]}],
                   "default_case": "small"},
                  {"id": "large", "kind": "answer", "template": "large"},
                  {"id": "small", "kind": "answer", "template": "small"}],
        "edges": [["start", "choose"], ["choose", "large", "large"], ["choose", "small", "small"]]})
    outer = ProgramArtifact.model_validate({"id": "outer", "nodes": [
        {"id": "call", "kind": "tool", "tool": "program_call", "args": {
            "program_id": "choice", "input": "choose", "arguments": {"count": 4}}},
        {"id": "done", "kind": "answer", "template": "{{call.output}}"}], "edges": [["call", "done"]]})
    engine.register_program(branch, persist=False)
    engine.register_program(outer, persist=False)
    async def scenario():
        try:
            small = await engine.run_program("choice", "small", "choose", arguments={"count": 1})
            assert small["reply"] == "small"
            result = await asyncio.wait_for(engine.run_program("outer", "outer", "choose"), 5)
            assert not result.get("error"), result
            assert result["reply"].startswith("{"), (result, engine.sessions["outer"].scratchpad.get("_node_out"))
            assert json.loads(result["reply"])["reply"] == "large"
            # A -> A must report failure, never fabricate the static final answer.
            engine._programs["outer"].nodes[0].args = {"program_id": "outer", "input": "choose"}
            failed = await asyncio.wait_for(engine.run_program("outer", "cycle", "choose"), 5)
            assert failed.get("error"), failed
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_approval_resumes_bound_snapshot_after_memory_is_lost(tmp_path, monkeypatch):
    engine, _, _, _, _ = build_task_engine(tmp_path, monkeypatch)
    observed = []
    def record(value: int) -> str:
        observed.append(value)
        return str(value)
    engine.registry.register(record, read_only=False)
    engine.hitl_mode = "strict"
    art = ProgramArtifact.model_validate({"id": "approval", "input_schema": {"type": "object",
        "properties": {"value": {"type": "integer"}}, "required": ["value"]},
        "nodes": [{"id": "record", "kind": "tool", "tool": "record", "args": {"value": "{{inputs.value}}"}},
                  {"id": "done", "kind": "answer", "template": "{{record.output}}"}],
        "edges": [["record", "done"]]})
    engine.register_program(art, persist=False)
    async def scenario():
        try:
            result = await engine.run_program("approval", "paused", "record", arguments={"value": 7})
            assert result.get("pending") and observed == [], result
            await asyncio.gather(*engine._session_saves.get("paused", ()))
            await engine.saver.save("paused", engine.sessions["paused"])
            engine.sessions.pop("paused")
            engine._thread_apps.pop("paused", None)
            engine._programs["approval"].nodes[0].args = {"value": 999}
            resumed = await engine.resume("paused", decision="approve")
            assert observed == [7], resumed
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_parameterized_program_never_keyword_routes():
    from app.program.router import ProgramRouter
    art = ProgramArtifact(id="q", nodes=[], input_schema={"type": "object"}, match={"keywords": ["查询"]})
    assert ProgramRouter.match("查询上海", [art]) is None


def test_cancelling_nested_program_releases_execution_locks(tmp_path, monkeypatch):
    engine, _, _, _, _ = build_task_engine(tmp_path, monkeypatch)
    async def scenario():
        started = asyncio.Event()
        async def wait_for_data() -> str:
            started.set()
            await asyncio.Event().wait()
            return "unreachable"
        engine.registry.register(wait_for_data, read_only=True)
        engine.register_program({"id": "child", "nodes": [{"id": "wait", "kind": "tool", "tool": "wait_for_data"}]}, persist=False)
        engine.register_program({"id": "parent", "nodes": [{"id": "call", "kind": "tool", "tool": "program_call",
            "args": {"program_id": "child", "input": "wait"}}]}, persist=False)
        task = asyncio.create_task(engine.run_program("parent", "cancel-parent", "wait"))
        try:
            await asyncio.wait_for(started.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not engine._program_lock.locked()
            assert not engine._lock_for("cancel-parent").locked()
            assert all(not engine._lock_for(tid).locked() for tid in engine.sessions if ":sub:program-" in tid)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await finish(engine)
    asyncio.run(scenario())


def test_program_call_rejects_implicit_parameters_and_different_fixed_tasks(monkeypatch):
    from app.tools_builtin import kernel
    from synapse_agent import SynapseState
    state = SynapseState(thread_id="main", messages=[{"role": "user", "content": "new task"}])
    monkeypatch.setattr(kernel, "_active_state", lambda: state)
    fixed = ProgramArtifact(id="fixed", nodes=[], provenance={"source_task": "old task"})
    parameterized = ProgramArtifact(id="query", nodes=[], input_schema={"type": "object"})
    agent = SimpleNamespace(_programs={"fixed": fixed, "query": parameterized},
                            _routable_programs={"fixed", "query"}, run_program=AsyncMock())
    async def scenario():
        assert json.loads(await kernel.program_call(ToolContext(agent=agent), "fixed"))["error_code"] == "program_not_applicable"
        assert json.loads(await kernel.program_call(ToolContext(agent=agent), "query"))["error_code"] == "invalid_params"
        agent.run_program.assert_not_called()
    asyncio.run(scenario())


@pytest.mark.parametrize("schema", [{"type": "string"}, {"type": "object", "$ref": "https://example.org/schema"}])
def test_invalid_input_schema_is_rejected(schema):
    with pytest.raises(ValueError):
        ProgramArtifact(id="q", nodes=[], input_schema=schema)


def test_program_call_keeps_parent_context_and_returns_pending(monkeypatch):
    from app.tools_builtin import kernel
    from app.graph_runtime.context import _ACTIVE_STATE
    from synapse_agent import SynapseState
    parent = SynapseState(thread_id="parent", messages=[{"role": "user", "content": "old"},
                                                       {"role": "user", "content": "current"}])
    art = ProgramArtifact(id="q", nodes=[])
    async def run(pid, child, message, **kwargs):
        assert message == "current"
        _ACTIVE_STATE.set(None)
        return {"pending": True, "reply": "审批中"}
    agent = SimpleNamespace(_programs={"q": art}, _routable_programs={"q"},
                            run_program=AsyncMock(side_effect=run), _thread_tool_groups={})
    async def scenario():
        token = _ACTIVE_STATE.set(parent)
        try:
            first = json.loads(await kernel.program_call(ToolContext(agent=agent), "q"))
            second = json.loads(await kernel.program_call(ToolContext(agent=agent), "q"))
            assert first["status"] == "pending" and first["next_action"]
            assert first["thread_id"] == second["thread_id"]
            agent.run_program.assert_awaited_once()
            assert _ACTIVE_STATE.get() is parent
        finally:
            _ACTIVE_STATE.reset(token)
    asyncio.run(scenario())
