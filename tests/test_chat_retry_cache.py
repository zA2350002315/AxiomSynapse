"""Failed SSE turns must report errors and allow the same message to retry."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.api import chat as api_chat
from app import bootstrap


@pytest.mark.parametrize("cached_result", [
    {"reply": "", "error": "Connection error"},
    {"reply": "", "stopped": True},
])
def test_failed_cached_turn_runs_again(monkeypatch, cached_result):
    monkeypatch.setattr(bootstrap, "_get_cached_request", lambda *_: {"result": cached_result})
    monkeypatch.setattr(bootstrap, "_cache_request", lambda _t, _r, entry: entry)
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)
    agent = SimpleNamespace(run=AsyncMock(return_value={"reply": "OK"}),
                            tracer=SimpleNamespace(events=lambda: []))
    ctx = SimpleNamespace(agent=agent, ensure_agent=lambda: "", running={},
                          svc=SimpleNamespace(replay_manager=None))

    async def collect():
        return [json.loads(frame[6:]) async for frame in api_chat._chat_sse(
            None, ctx, "retry", "hello", "test", "same-request") if frame.startswith(b"data: ")]

    events = asyncio.run(collect())
    agent.run.assert_awaited_once()
    assert next(event for event in events if event["type"] == "done")["reply"] == "OK"


def test_engine_error_is_not_an_empty_success(monkeypatch):
    monkeypatch.setattr(bootstrap, "_get_cached_request", lambda *_: None)
    monkeypatch.setattr(bootstrap, "_cache_request", lambda _t, _r, entry: entry)
    monkeypatch.setattr(api_chat, "await_engine", lambda coro: coro)
    agent = SimpleNamespace(run=AsyncMock(return_value={"error": "Connection error"}),
                            tracer=SimpleNamespace(events=lambda: []))
    ctx = SimpleNamespace(agent=agent, ensure_agent=lambda: "", running={})

    async def collect():
        return [json.loads(frame[6:]) async for frame in api_chat._chat_sse(
            None, ctx, "retry", "hello", "test", "request") if frame.startswith(b"data: ")]

    events = asyncio.run(collect())
    assert any(event["type"] == "error" for event in events)
    assert not any(event["type"] == "done" for event in events)


def test_successful_cached_turn_is_replayed(monkeypatch):
    monkeypatch.setattr(bootstrap, "_get_cached_request", lambda *_: {"result": {"reply": "cached OK"}})

    async def collect():
        return [json.loads(frame[6:]) async for frame in api_chat._chat_sse(
            None, None, "retry", "hello", "test", "request")]

    events = asyncio.run(collect())
    assert events == [
        {"type": "token", "content": "cached OK"},
        {"type": "done", **api_chat._done_fields({"reply": "cached OK"}), "cached": True},
    ]


def test_ask_skips_planning():
    from app.graph_runtime.nodes.planner import planner_node
    from synapse_agent import SynapseState
    from app.services.state_schema import sp

    state = SynapseState(thread_id="ask", messages=[{"role": "user", "content": "hello"}])
    sp.set(state, "_chat_only", True)
    ctx = SimpleNamespace(scene_hint=None, agent=SimpleNamespace(), router=SimpleNamespace(chat=AsyncMock()),
                          registry=SimpleNamespace(list_tools=Mock(side_effect=AssertionError("planning ran"))))
    deps = dict.fromkeys(("build_system_prompt", "build_planner_prompt", "session_io", "validate_json",
                          "PlannerOutput", "StructuredOutputError", "_NODE_TIMEOUT", "_PLANNER_MAX_TOKENS",
                          "LAST_MODEL_KEY", "LAST_USAGE_KEY", "NODE_DETAIL_KEY"))
    deps["StructuredOutputError"] = ValueError
    assert asyncio.run(planner_node(state, ctx, deps)) is state
    ctx.registry.list_tools.assert_not_called()
    ctx.router.chat.assert_not_awaited()
    assert not state.scratchpad.get("_planner_timeout")
