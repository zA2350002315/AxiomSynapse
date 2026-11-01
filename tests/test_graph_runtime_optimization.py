"""Graph commit, checkpoint and parallel execution regressions."""
import asyncio
import logging
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from synapse_agent import SynapseGraph, SynapseState, ToolRegistry
from synapse_agent.checkpoint import MemoryCheckpointSaver
from synapse_agent.core import checkpoint_observer
from app.graph_runtime.nodes.tools import tool_node
from app.durable_execution.task_manager import TaskManager
from app.graph_runtime.nodes import tools as tool_nodes


async def run_batch(state, execute, registry=None):
    if registry is None:
        registry = ToolRegistry()
        for name in ("a", "b"):
            registry.register(lambda: None, name=name, read_only=True)
    context = SimpleNamespace(registry=registry, sensitive=set(), max_empty_yields=0,
                              _check_anomaly=lambda *a, **kw: None)
    deps = {"TOOL_CALL_KEY": "_tool_call", "FORCE_APPROVE": set(),
            "ENGINE_WARNS_KEY": "_engine_warns", "logger": logging.getLogger(__name__),
            "_exec_one": execute}
    return await tool_node(state, context, deps)


def batch_state(**kwargs):
    return SynapseState(thread_id="batch", tool_calls=[
        {"id": name, "action": name, "args": {}} for name in ("a", "b")], **kwargs)


@pytest.mark.parametrize("failure", ["exception", "unknown_target"])
def test_router_failure_commits_completed_node(failure):
    async def scenario():
        saver = MemoryCheckpointSaver()
        graph = SynapseGraph(checkpoint_saver=saver)
        effects, ended, phases = [], [], []
        @graph.node("write")
        async def write(state):
            effects.append("written")
            state.scratchpad["written"] = True
            return state
        @graph.router("write")
        def route(state):
            if failure == "exception":
                raise RuntimeError("broken route")
            return "missing_node"
        graph.set_entry_point("write")
        graph.on_node_end(lambda name, state: ended.append((name, state.error)))
        async def observe(graph, state, phase):
            phases.append((phase, state.model_copy(deep=True)))
        token = checkpoint_observer.set(observe)
        try:
            result = await graph.run(SynapseState(thread_id="route-failure"))
        finally:
            checkpoint_observer.reset(token)
        saved = await saver.load(result.thread_id)
        assert saved is not None and saved.scratchpad["written"]
        assert saved.error == result.error and "router:write" in saved.error
        assert saved.step_count == 1 and saved.next_node is None
        assert effects == ["written"] and ended == [("write", result.error)]
        assert [phase for phase, _ in phases] == ["before_node", "after_node"]
        assert phases[-1][1].error == result.error
    asyncio.run(scenario())


def test_parallel_scratchpad_is_copied_once_per_branch():
    copies = []
    class Probe:
        def __deepcopy__(self, memo):
            copies.append(1)
            return Probe()
    state = batch_state(scratchpad={"probe": Probe()})
    async def execute(local, call):
        return local
    asyncio.run(run_batch(state, execute))
    assert len(copies) == 2


def test_parallel_branch_cannot_mutate_historical_messages():
    state = batch_state(messages=[{"role": "user", "content": {"value": "original"}}])
    async def execute(local, call):
        local.messages[0]["content"]["value"] = call["action"]
        local.messages.append({"role": "tool", "content": call["action"]})
    asyncio.run(run_batch(state, execute))
    assert state.messages[0]["content"]["value"] == "original"
    assert [message["content"] for message in state.messages[1:]] == ["a", "b"]


def test_checkpoint_pointer_and_step_commit_in_one_transaction(tmp_path, monkeypatch):
    manager = TaskManager(str(tmp_path / "tasks.db"))
    task = manager.create_task("checkpoint", {})
    manager.update_progress(task.task_id, 2, 0.4, total_steps=5)
    statements = []
    original = manager._get_conn
    @contextmanager
    def traced():
        with original() as connection:
            connection.set_trace_callback(statements.append)
            yield connection
    monkeypatch.setattr(manager, "_get_conn", traced)
    checkpoint = manager.save_checkpoint(task.task_id, "thread", 3, "next", {"value": 1})
    saved = manager.get_task(task.task_id)
    assert saved.last_checkpoint_id == checkpoint.checkpoint_id
    assert saved.current_step == 3 and saved.progress == 0.4
    assert sum(sql == "COMMIT" for sql in statements) == 1


def test_checkpoint_update_failure_rolls_back_snapshot(tmp_path):
    manager = TaskManager(str(tmp_path / "tasks.db"))
    task = manager.create_task("checkpoint", {})
    with manager._get_conn() as connection:
        connection.execute("""CREATE TRIGGER reject_pointer BEFORE UPDATE OF last_checkpoint_id ON tasks
                            BEGIN SELECT RAISE(ABORT, 'pointer write failed'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="pointer write failed"):
        manager.save_checkpoint(task.task_id, "thread", 1, "next", {"value": 1})
    assert manager.get_latest_checkpoint(task.task_id) is None
    assert manager.get_task(task.task_id).last_checkpoint_id is None


def test_parallel_results_merge_only_changes_and_counter_deltas():
    state = batch_state(scratchpad={"left": "original", "right": "original", "remove": True,
                                    "_tool_cache_hits": 5})
    async def execute(local, call):
        if call["action"] == "a":
            local.scratchpad["left"] = "a"
            local.scratchpad.pop("remove")
        else:
            local.scratchpad["right"] = "b"
        local.scratchpad["_tool_cache_hits"] += 1
    asyncio.run(run_batch(state, execute))
    assert state.scratchpad["left"] == "a" and state.scratchpad["right"] == "b"
    assert "remove" not in state.scratchpad
    assert state.scratchpad["_tool_cache_hits"] == 7


def test_parallel_branches_do_not_copy_discarded_tool_history():
    copies = []
    class Probe:
        def __deepcopy__(self, memo):
            copies.append(1)
            return Probe()
    state = batch_state(tool_calls_log=[{"name": "old", "ok": True, "probe": Probe()}])
    async def execute(local, call):
        assert local.tool_calls_log == []
    asyncio.run(run_batch(state, execute))
    assert copies == []
    assert len(state.tool_calls_log) == 1


@pytest.mark.parametrize("first_read_only,second_read_only", [(False, True), (True, False), (None, True)])
def test_side_effect_calls_are_ordered_barriers(first_read_only, second_read_only):
    registry = ToolRegistry()
    registry.register(lambda: None, name="a", read_only=first_read_only)
    registry.register(lambda: None, name="b", read_only=second_read_only)
    events = []
    async def execute(local, call):
        name = call["action"]
        events.append(name + "-start")
        if name == "a":
            await asyncio.sleep(0.01)
        events.append(name + "-end")
    asyncio.run(run_batch(batch_state(), execute, registry))
    assert events == ["a-start", "a-end", "b-start", "b-end"]


def test_independent_read_calls_still_overlap():
    async def scenario():
        ready = asyncio.Event()
        entered = []
        async def execute(local, call):
            entered.append(call["id"])
            if len(entered) == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), 1)
            local.messages.append({"role": "tool", "content": call["id"]})
        state = await run_batch(batch_state(), execute)
        assert [message["content"] for message in state.messages] == ["a", "b"]
    asyncio.run(scenario())


def test_parallel_capacity_reuses_io_workers_without_dropping_calls(monkeypatch):
    monkeypatch.setattr(tool_nodes, "get_config", lambda: SimpleNamespace(server=SimpleNamespace(io_workers=2)))
    async def scenario():
        active = maximum = completed = 0
        async def execute(local, call):
            nonlocal active, maximum, completed
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0.01)
            active -= 1
            completed += 1
        state = batch_state()
        state.tool_calls = [{"id": str(i), "action": "a", "args": {}} for i in range(7)]
        await run_batch(state, execute)
        assert completed == 7 and maximum == 2
    asyncio.run(scenario())


def test_read_queue_fills_free_slot_before_slow_peer_finishes(monkeypatch):
    monkeypatch.setattr(tool_nodes, "get_config", lambda: SimpleNamespace(server=SimpleNamespace(io_workers=2)))
    async def scenario():
        third_started = asyncio.Event()
        async def execute(local, call):
            if call["id"] == "0":
                # The third read can start when the second completes; it must
                # not wait for this unrelated slow first read.
                await asyncio.wait_for(third_started.wait(), 1)
            if call["id"] == "2":
                third_started.set()
            local.messages.append({"role": "tool", "tool_call_id": call["id"], "content": call["id"]})
        state = batch_state()
        state.tool_calls = [{"id": str(i), "action": "a", "args": {}} for i in range(3)]
        await run_batch(state, execute)
        assert [m["content"] for m in state.messages] == ["0", "1", "2"]
    asyncio.run(scenario())


@pytest.mark.parametrize("outcomes,expected", [([False, False], 4), ([False, True], 0), ([True, False], 1)])
def test_parallel_failure_streak_follows_ordered_results(outcomes, expected):
    state = batch_state(scratchpad={"_tool_fail_streak": 2})
    async def execute(local, call):
        ok = outcomes[0 if call["action"] == "a" else 1]
        local.scratchpad["_tool_fail_streak"] = 0 if ok else local.scratchpad["_tool_fail_streak"] + 1
        local.tool_calls_log.append({"id": call["id"], "name": call["action"], "ok": ok})
    asyncio.run(run_batch(state, execute))
    assert state.scratchpad["_tool_fail_streak"] == expected


def test_read_queue_counts_trailing_empty_results_in_call_order():
    state = batch_state(scratchpad={"_empty_yield_streak": 2})
    state.tool_calls = [{"id": str(i), "action": "a", "args": {}} for i in range(3)]
    async def execute(local, call):
        local.scratchpad["_empty_yield_streak"] = 0 if call["id"] == "0" else 3
    asyncio.run(run_batch(state, execute))
    assert state.scratchpad["_empty_yield_streak"] == 2


def test_cancelled_read_batch_does_not_start_later_write(monkeypatch):
    monkeypatch.setattr(tool_nodes, "get_config", lambda: SimpleNamespace(server=SimpleNamespace(io_workers=2)))
    async def scenario():
        registry = ToolRegistry()
        registry.register(lambda: None, name="a", read_only=True)
        registry.register(lambda: None, name="b", read_only=False)
        ready = asyncio.Event()
        started = []
        async def execute(local, call):
            started.append(call["id"])
            if len(started) == 2:
                ready.set()
            await asyncio.Event().wait()
        state = batch_state()
        state.tool_calls = [{"id": str(i), "action": "a", "args": {}} for i in range(4)]
        state.tool_calls.append({"id": "write", "action": "b", "args": {}})
        running = asyncio.create_task(run_batch(state, execute, registry))
        await asyncio.wait_for(ready.wait(), 1)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert started == ["0", "1"]
    asyncio.run(scenario())


def test_real_file_read_observes_earlier_write_in_same_batch(tmp_path):
    from pathlib import Path
    from tests.test_agent_engine import tc
    from tests.test_parallel_tools import make_multi_agent
    output = tmp_path / "result.txt"
    agent = make_multi_agent(tmp_path, [[
        tc("write_snapshot", {"path": str(output)}, cid="write"),
        tc("read_snapshot", {"path": str(output)}, cid="read")], "完成"], hitl_mode="full")
    async def write_snapshot(path: str) -> str:
        await asyncio.sleep(0.01)
        Path(path).write_text("ready", encoding="utf-8")
        return path
    def read_snapshot(path: str) -> str:
        return Path(path).read_text(encoding="utf-8")
    agent.registry.register(write_snapshot, read_only=False)
    agent.registry.register(read_snapshot, read_only=True)
    asyncio.run(agent.run("file-dependency", "写入文件后检查实际内容"))
    entries = agent.sessions["file-dependency"].tool_calls_log
    assert [entry["ok"] for entry in entries] == [True, True]
    assert entries[1]["result_preview"] == "ready"
