import asyncio
import json
from types import SimpleNamespace

import pytest

from synapse_agent import END, SynapseGraph, SynapseState


def test_zero_step_limit_finishes_more_than_previous_default():
    graph = SynapseGraph(state_schema=SynapseState)
    async def step(state):
        return state
    graph.add_node("step", step)
    graph.add_router("step", lambda state: END if state.step_count >= 80 else "step")
    graph.set_entry_point("step")
    state = asyncio.run(graph.run(SynapseState(thread_id="unlimited", max_steps=0)))
    assert state.step_count == 80


def test_default_run_has_no_deadline(monkeypatch):
    from app.agent_engine.run_mixin import RunMixin
    monkeypatch.delenv("SA_RUN_WALL_LIMIT", raising=False)
    state = SynapseState(thread_id="unlimited", max_steps=0)
    RunMixin._apply_run_params(SimpleNamespace(), state, "code", None)
    assert state.deadline_ts is None


def test_explicit_program_budget_still_works_with_unlimited_parent(monkeypatch):
    from app.agent_engine.run_mixin import RunMixin
    monkeypatch.setenv("SA_RUN_WALL_LIMIT", "0")
    state = SynapseState(thread_id="program", max_steps=0)
    RunMixin._apply_run_params(SimpleNamespace(), state, "code", {"budget": {"max_steps": 12, "deadline_s": 30}})
    assert state.max_steps == 12
    assert state.deadline_ts is not None


def test_runtime_settings_preserve_unlimited(tmp_path, monkeypatch):
    from app.config import runtime
    from app.agent_engine.settings_mixin import SettingsMixin
    monkeypatch.setattr(runtime, "_CONFIG_PATH", tmp_path / "runtime.json")
    runtime.save_runtime_settings(max_steps=0)
    assert runtime.load_runtime_settings()["max_steps"] == 0
    assert runtime.get_max_steps() == 0
    agent = SimpleNamespace()
    assert SettingsMixin.set_max_steps(agent, 0) == 0


def test_unlimited_run_can_be_cancelled():
    async def scenario():
        entered = asyncio.Event()
        graph = SynapseGraph(state_schema=SynapseState)
        async def step(state):
            entered.set()
            await asyncio.sleep(0)
            return state
        graph.add_node("step", step)
        graph.add_router("step", lambda _: "step")
        graph.set_entry_point("step")
        task = asyncio.create_task(graph.run(SynapseState(thread_id="cancel", max_steps=0)))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            if not task.done():
                task.cancel()
    asyncio.run(scenario())


def test_context_budget_is_not_capped_at_200000(tmp_path, monkeypatch):
    from starlette.requests import Request
    from app.api_models import handle_settings_post
    from app.config import runtime
    monkeypatch.setattr(runtime, "_CONFIG_PATH", tmp_path / "runtime.json")
    request = Request({"type": "http", "headers": []})
    request._body = json.dumps({"max_context_tokens": 500000}).encode()
    agent = SimpleNamespace(max_steps=0, hitl_mode="default", max_context_tokens=60000)
    ctx = SimpleNamespace(agent=agent, ensure_agent=lambda: "")
    response = asyncio.run(handle_settings_post(request, ctx=ctx))
    assert response.status_code == 200
    assert agent.max_context_tokens == 500000
