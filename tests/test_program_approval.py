"""Parent approvals continue the existing child instead of replaying its tools."""
import asyncio
import json

import pytest

from synapse_agent import LLMResult
from tests.test_program_lifecycle import build_task_engine, finish


def approval_engine(tmp_path, monkeypatch, *, two_steps=False, batch=False):
    engine, adapter, _, _, _ = build_task_engine(tmp_path, monkeypatch)
    writes = []
    def record(value: int) -> str:
        writes.append(value)
        return json.dumps({"written": value})
    engine.registry.register(record, read_only=False)
    engine.hitl_mode = "default"
    engine.sensitive.add("record")
    nodes = [{"id": "first", "kind": "tool", "tool": "record", "args": {"value": 7}}]
    if two_steps:
        nodes.append({"id": "second", "kind": "tool", "tool": "record", "args": {"value": 8}})
    nodes.append({"id": "done", "kind": "answer", "template": "已写入"})
    engine.register_program({"id": "child", "nodes": nodes,
        "edges": [[a["id"], b["id"]] for a, b in zip(nodes, nodes[1:])]}, persist=False, acceptance_passed=True)
    observed = []
    def observe(value: str) -> str:
        observed.append(value)
        return value
    engine.registry.register(observe, read_only=True)
    async def chat(messages, **kwargs):
        adapter.index += 1
        if adapter.index == 1:
            calls = [{"id": "child-call", "type": "function", "function": {
                "name": "program_call", "arguments": json.dumps({"program_id": "child", "input": "write"})}}]
            if batch:
                calls.insert(0, {"id": "before", "type": "function", "function": {"name": "observe", "arguments": '{"value":"before"}'}})
                calls.append({"id": "after", "type": "function", "function": {"name": "observe", "arguments": '{"value":"after"}'}})
            return LLMResult(content="", model="fixture", tool_calls=calls)
        return LLMResult(content="已根据子程序实际结果结束", model="fixture")
    adapter.chat = chat
    engine._build_graph()
    return engine, adapter, writes, observed


@pytest.mark.parametrize("decision", ["approve", "reject"])
@pytest.mark.parametrize("reload", [False, True])
def test_parent_decision_reaches_child_once(tmp_path, monkeypatch, decision, reload):
    engine, adapter, writes, _ = approval_engine(tmp_path, monkeypatch)
    async def scenario():
        try:
            pending = await engine.run("parent", "write")
            assert pending.get("pending"), pending
            assert pending["tool_call"]["action"] == "record"
            assert writes == [] and adapter.index == 1
            if reload:
                await asyncio.gather(*[t for tasks in engine._session_saves.values() for t in tasks])
                for tid, state in engine.sessions.items():
                    await engine.saver.save(tid, state)
                engine.sessions.clear()
                engine._thread_apps.clear()
            result = await engine.resume("parent", decision=decision)
            assert not result.get("pending"), result
            assert writes == ([7] if decision == "approve" else [])
            again = await engine.resume("parent", decision="approve")
            assert again.get("error")
            assert writes == ([7] if decision == "approve" else [])
            child_ids = [tid for tid in engine.sessions if ":sub:program-" in tid]
            assert len(child_ids) == 1
            assert not engine.sessions[child_ids[0]].scratchpad.get("_interrupt")
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_each_child_effect_has_its_own_parent_approval(tmp_path, monkeypatch):
    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch, two_steps=True)
    async def scenario():
        try:
            assert (await engine.run("parent", "write")).get("pending")
            second = await engine.resume("parent", decision="approve")
            assert second.get("pending") and writes == [7]
            assert second["tool_call"]["args"] == {"value": 8}
            assert not (await engine.resume("parent", decision="approve")).get("pending")
            assert writes == [7, 8]
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_api_retries_refresh_approval_without_consuming_the_next_one(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import api_chat
    from tests.test_backend_followup import request

    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch, two_steps=True)
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)
    ctx = SimpleNamespace(agent=engine, ensure_agent=lambda: False)

    async def send(approval_id=None):
        body = {"thread_id": "parent", "decision": "approve"}
        if approval_id:
            body["approval_id"] = approval_id
        response = await api_chat.handle_resume(request(body, "/api/resume"), ctx)
        return json.loads(response.body)["data"]

    async def scenario():
        try:
            initial = await engine.run("parent", "write")
            first_id = initial["approval_id"]
            assert (await send())["approval_id"] == first_id
            assert writes == []
            second, duplicate = await asyncio.gather(send(first_id), send(first_id))
            assert second["approval_id"] != first_id
            assert second == duplicate
            assert writes == [7]
            finished = await send(second["approval_id"])
            assert not finished.get("pending")
            assert (await send(second["approval_id"]))["reply"] == finished["reply"]
            assert writes == [7, 8]
        finally:
            await finish(engine)

    asyncio.run(scenario())


def test_new_approval_gets_its_own_timeout_and_survives_reload(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.agent_engine import approval_mixin
    from app.config import get_config

    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch, two_steps=True)
    monkeypatch.setattr(get_config().hitl, "approval_timeout_s", 60)

    async def scenario():
        try:
            first = await engine.run("parent", "write")
            now = datetime.now(timezone.utc)
            original = (now - timedelta(seconds=55)).isoformat()
            engine.sessions["parent"].scratchpad["_interrupt"]["requested_at"] = original
            second = await engine.resume("parent", approval_id=first["approval_id"])
            assert second["pending"] and second["requested_at"] != original
            assert writes == [7]
            await asyncio.gather(*(t for group in engine._session_saves.values() for t in group))
            engine.sessions.clear()
            engine._thread_apps.clear()

            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return now + timedelta(seconds=8)

            monkeypatch.setattr(approval_mixin, "datetime", Clock)
            assert not (await engine.resume("parent", approval_id=second["approval_id"])).get("pending")
            assert writes == [7, 8]
        finally:
            await finish(engine)

    asyncio.run(scenario())


def test_batch_stops_at_child_approval_and_preserves_completed_calls(tmp_path, monkeypatch):
    engine, _, writes, observed = approval_engine(tmp_path, monkeypatch, batch=True)
    async def scenario():
        try:
            assert (await engine.run("parent", "write")).get("pending")
            assert observed == ["before"] and writes == []
            assert engine.sessions["parent"].tool_calls_log[0]["progress"]["changed"]
            result = await engine.resume("parent", decision="approve")
            assert not result.get("pending"), result
            assert observed == ["before", "after"] and writes == [7]
            ids = [call["id"] for call in engine.sessions["parent"].tool_calls_log]
            assert ids == ["before", "child-call", "after"]
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_parent_expiry_and_rejection_stop_remaining_batch(tmp_path, monkeypatch):
    from app.config import get_config
    engine, _, writes, observed = approval_engine(tmp_path, monkeypatch, batch=True)
    monkeypatch.setattr(get_config().hitl, "approval_timeout_s", 1)
    async def scenario():
        try:
            assert (await engine.run("parent", "write")).get("pending")
            engine.sessions["parent"].scratchpad["_interrupt"]["requested_at"] = "2000-01-01T00:00:00+00:00"
            result = await engine.resume("parent", decision="approve")
            assert not result.get("pending")
            assert writes == [] and observed == ["before"]
            assert not engine.sessions["parent"].scratchpad.get("_deferred_calls")
            child = next(state for tid, state in engine.sessions.items() if ":sub:program-" in tid)
            assert not child.scratchpad.get("_interrupt")
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_parent_consumes_child_already_approved_directly(tmp_path, monkeypatch):
    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch)
    async def scenario():
        try:
            assert (await engine.run("parent", "write")).get("pending")
            child_id = engine.sessions["parent"].scratchpad["_program_child_wait"]["thread_id"]
            await engine.resume(child_id, decision="approve")
            assert writes == [7]
            result = await engine.resume("parent", decision="approve")
            assert not result.get("pending") and writes == [7]
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_parent_cannot_treat_an_incomplete_child_as_completed(tmp_path, monkeypatch):
    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch)
    async def scenario():
        try:
            assert (await engine.run("parent", "write")).get("pending")
            child_id = engine.sessions["parent"].scratchpad["_program_child_wait"]["thread_id"]
            engine.sessions[child_id].scratchpad.pop("_interrupt")
            result = await engine.resume("parent", decision="approve")
            assert result.get("error") and writes == []
            assert engine.sessions["parent"].scratchpad.get("_interrupt")
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_new_message_after_reload_keeps_pending_parent_child_link(tmp_path, monkeypatch):
    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch)
    async def scenario():
        try:
            assert (await engine.run("parent", "write")).get("pending")
            await asyncio.gather(*[t for tasks in engine._session_saves.values() for t in tasks])
            await engine.saver.save("parent", engine.sessions["parent"])
            engine.sessions.pop("parent")
            result = await engine.run("parent", "new message")
            assert result.get("error") and writes == [], result
            assert engine.sessions["parent"].scratchpad.get("_program_child_wait")
            assert not (await engine.resume("parent", decision="approve")).get("pending")
            assert writes == [7]
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_strict_mode_retains_only_the_current_parent_call_approval(tmp_path, monkeypatch):
    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch)
    engine.hitl_mode = "strict"
    engine._build_graph()
    async def scenario():
        try:
            first = await engine.run("parent", "write")
            assert first.get("pending") and first["tool_call"]["action"] == "program_call"
            child = await engine.resume("parent", decision="approve")
            assert child.get("pending") and child["tool_call"]["action"] == "record"
            result = await engine.resume("parent", decision="approve")
            assert not result.get("pending") and writes == [7]
            assert "human_decision" not in engine.sessions["parent"].scratchpad
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_resumed_child_uses_the_current_execution_role(tmp_path, monkeypatch):
    from app.security.context import execution_role
    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch)
    async def scenario():
        try:
            assert (await engine.run("parent", "write")).get("pending")
            token = execution_role.set("restricted")
            try:
                result = await engine.resume("parent", decision="approve")
            finally:
                execution_role.reset(token)
            assert not result.get("pending") and writes == []
        finally:
            await finish(engine)
    asyncio.run(scenario())


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_explicit_approval_at_program_entry_cannot_be_skipped(tmp_path, monkeypatch, decision):
    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch)
    engine.hitl_mode = "full"
    engine.register_program({"id": "explicit", "nodes": [
        {"id": "approve", "kind": "hitl"},
        {"id": "write", "kind": "tool", "tool": "record", "args": {"value": 9}},
        {"id": "done", "kind": "answer", "template": "done"}],
        "edges": [["approve", "write"], ["write", "done"]]}, persist=False)
    async def scenario():
        try:
            pending = await engine.run_program("explicit", "explicit", "write")
            assert pending.get("pending") and writes == [], pending
            result = await engine.resume("explicit", decision=decision)
            assert not result.get("pending") and writes == ([9] if decision == "approve" else [])
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_explicit_approval_continues_to_its_declared_branch(tmp_path, monkeypatch):
    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch)
    engine.hitl_mode = "full"
    engine.register_program({"id": "branched", "nodes": [
        {"id": "approve", "kind": "hitl"},
        {"id": "write", "kind": "tool", "tool": "record", "args": {"value": 9}},
        {"id": "choose", "kind": "branch", "cases": [{"id": "skip", "conditions": [
            {"left": 1, "op": "eq", "right": 1}]}], "default_case": "write"},
        {"id": "done", "kind": "answer", "template": "no change"}],
        "edges": [["approve", "choose"], ["choose", "done", "skip"],
                  ["choose", "write", "write"], ["write", "done"]]}, persist=False)
    async def scenario():
        try:
            assert (await engine.run_program("branched", "branched", "choose")).get("pending")
            result = await engine.resume("branched", decision="approve")
            assert result["reply"] == "no change" and writes == [], result
        finally:
            await finish(engine)
    asyncio.run(scenario())


def test_cyclic_program_starts_at_its_declared_approval(tmp_path, monkeypatch):
    engine, _, writes, _ = approval_engine(tmp_path, monkeypatch)
    engine.hitl_mode = "full"
    engine.register_program({"id": "cyclic", "nodes": [
        {"id": "approve", "kind": "hitl"},
        {"id": "write", "kind": "tool", "tool": "record", "args": {"value": 9}}],
        "edges": [["approve", "write"], ["write", "approve"]]}, persist=False)
    async def scenario():
        try:
            assert (await engine.run_program("cyclic", "cyclic", "write")).get("pending")
            assert writes == []
            await engine.resume("cyclic", decision="reject")
            assert writes == []
        finally:
            await finish(engine)
    asyncio.run(scenario())
