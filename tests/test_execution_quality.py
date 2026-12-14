import asyncio
import ast
import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from synapse_agent import SynapseState


def test_backend_logging_does_not_use_print_flush_argument():
    root = Path(__file__).resolve().parents[1] / "app"
    invalid = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "logger"
                    and any(keyword.arg == "flush" for keyword in node.keywords)):
                invalid.append(f"{path.name}:{node.lineno}")
    assert not invalid


def test_history_below_context_budget_is_kept():
    from app.memory.session_io import trim_history
    state = SynapseState(thread_id="history", messages=[
        {"role": "user" if i % 2 == 0 else "assistant", "content": str(i)} for i in range(100)])
    before = copy.deepcopy(state.messages)
    assert trim_history(state, token_budget=60000) == []
    assert state.messages == before


def test_summary_sees_full_details_and_keeps_full_handoff():
    from app.memory.session_io import compress_history
    detail = "x" * 7000 + "IMPORTANT_DETAIL_AT_THE_END"
    handoff = "完整交接" * 250
    agent = SimpleNamespace(router=SimpleNamespace(chat=AsyncMock(return_value=SimpleNamespace(content=handoff))),
                            _active_model=lambda: "test")
    state = SynapseState(thread_id="summary")
    summary = asyncio.run(compress_history(agent, state, [{"role": "user", "content": detail}]))
    assert detail in str(agent.router.chat.call_args)
    assert summary == handoff


def test_message_count_alone_does_not_drop_history(monkeypatch):
    from app.agent_engine.message_manager import enforce_message_cap
    for key in ("SA_MAX_MESSAGES", "SA_SUMMARY_THRESHOLD"):
        monkeypatch.delenv(key, raising=False)
    state = SynapseState(thread_id="messages", messages=[{"role": "user", "content": str(i)} for i in range(250)])
    stats = asyncio.run(enforce_message_cap(SimpleNamespace(), state))
    assert stats["action"] == "none" and len(state.messages) == 250


def test_tool_arguments_with_same_long_prefix_are_distinct():
    from app.graph_runtime.loop_guard import args_key
    assert args_key({"content": "x" * 1000 + "first"}) != args_key({"content": "x" * 1000 + "second"})


def test_default_retrieval_has_no_total_count_cap():
    from app.graph_runtime.loop_guard import RETRIEVAL_MAX
    assert RETRIEVAL_MAX == 0


def test_failed_handoff_restores_original_history(monkeypatch):
    from app.agent_engine.run_mixin import RunMixin
    from app.memory import session_io
    monkeypatch.setattr(session_io, "effective_context_budget", lambda _: 1)
    state = SynapseState(thread_id="restore", messages=[{"role": "user", "content": str(i)} for i in range(100)])
    before = copy.deepcopy(state.messages)
    agent = SimpleNamespace(router=SimpleNamespace(chat=AsyncMock(side_effect=RuntimeError("unavailable"))),
                            _active_model=lambda: "test")
    asyncio.run(RunMixin._prepare_history(agent, state))
    assert state.messages == before


def test_workflow_llm_receives_complete_upstream_output(tmp_path):
    from app.program.debug_run import run_workflow_debug
    from tests.test_memory import make_agent
    payload = "start" + "x" * 10000 + "MIDDLE_FACT" + "y" * 10000 + "end"
    seen = []
    agent = make_agent(tmp_path, ["completed"], on_messages=lambda msgs: seen.append(copy.deepcopy(msgs)))
    def large_source() -> str:
        return payload
    agent.registry.register(large_source)
    artifact = {
        "id": "full-output", "version": 1, "task": {"description": "read all data", "intent": "read"},
        "nodes": [{"id": "source", "kind": "tool", "tool": "large_source", "args": {}},
                  {"id": "answer", "kind": "llm", "prompt": "Use the complete source"}],
        "edges": [["source", "answer"]], "provenance": {"compiled_by": "manual"},
    }
    result = asyncio.run(run_workflow_debug(agent, artifact, "read all data", max_steps=0))
    assert not result["error"]
    assert any(payload in str(message.get("content", "")) for batch in seen for message in batch)


def test_successful_reads_with_similar_arguments_are_not_locked(tmp_path):
    from app.graph_runtime.loop_guard import args_key
    from tests.test_memory import make_agent
    agent = make_agent(tmp_path, [])
    state = SynapseState(thread_id="successful-reads")
    for i in range(10):
        args = {"path": f"src/modules/module_{i}.py", "offset": i * 100}
        state.tool_calls_log.append({"name": "read_file_lines", "ok": True, "args_key": args_key(args)})
        agent._check_anomaly(state, "read_file_lines", args, True)
    assert not state.scratchpad.get("_stop_lock")


def test_empty_searches_do_not_force_early_completion(tmp_path):
    from tests.test_memory import make_agent
    from tests.test_agent_engine import tc
    script = [tc("empty_listing", {"query": str(i)}) for i in range(5)] + ["finished"]
    agent = make_agent(tmp_path, script)
    visited = []
    def empty_listing(query: str) -> str:
        visited.append(query)
        return ""
    agent.registry.register(empty_listing)
    result = asyncio.run(agent.run("empty-results", "Check all directories"))
    assert visited == [str(i) for i in range(5)]
    assert result["reply"] == "finished"


def test_first_context_pressure_can_create_handoff(monkeypatch):
    from app.memory import session_io
    state = SynapseState(thread_id="context-pressure")
    messages = [{"role": "user", "content": "x" * 10000}]
    handoff = [{"role": "system", "content": "完整交接"}]
    reset = AsyncMock(return_value=handoff)
    monkeypatch.setattr(session_io, "_active_is_local", lambda _: False)
    monkeypatch.setattr(session_io, "effective_context_budget", lambda _: 100)
    monkeypatch.setattr(session_io, "_context_reset", reset)
    assert asyncio.run(session_io.maybe_compress_budget(SimpleNamespace(), state, messages)) == handoff
    reset.assert_awaited_once()


def test_oversized_tool_output_is_preserved_on_disk(tmp_path, monkeypatch):
    from tests.test_memory import make_agent
    from tests.test_agent_engine import tc
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    payload = "x" * 100000 + "IMPORTANT_END"
    def oversized_source() -> str:
        return payload
    agent = make_agent(tmp_path, [tc("oversized_source", {}), "finished"], max_context_tokens=6000)
    agent.registry.register(oversized_source)
    result = asyncio.run(agent.run("oversized", "read data"))
    assert result["reply"] == "finished"
    files = list((tmp_path / "tool_outputs").rglob("*"))
    assert any(path.is_file() and path.read_text(encoding="utf-8") == payload for path in files)
