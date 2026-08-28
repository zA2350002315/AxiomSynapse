"""验收场景 3：防死循环保护。

无限循环跳转时，引擎在达到 max_steps 时自动中断并抛出 MaxStepsExceededError。
"""
import asyncio

import pytest

from synapse_agent import MaxStepsExceededError, SynapseGraph, SynapseState


def run(coro):
    return asyncio.run(coro)


def test_self_loop_interrupted_at_max_steps():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("loop_a")
    async def loop_a(state):
        state.scratchpad["executions"] = state.scratchpad.get("executions", 0) + 1
        return state

    @app.router("loop_a")
    async def route_self(state):
        return "loop_a"  # 无限自环

    app.set_entry_point("loop_a")

    with pytest.raises(MaxStepsExceededError) as excinfo:
        run(app.run(SynapseState(thread_id="self-loop", max_steps=10)))

    assert excinfo.value.step_count == 10
    assert excinfo.value.max_steps == 10
    assert "10" in str(excinfo.value)


def test_two_node_infinite_loop_interrupted():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("ping")
    async def ping(state):
        state.scratchpad["n"] = state.scratchpad.get("n", 0) + 1
        return state

    @app.node("pong")
    async def pong(state):
        return state

    @app.router("ping")
    async def r1(state):
        return "pong"

    @app.router("pong")
    async def r2(state):
        return "ping"

    app.set_entry_point("ping")

    with pytest.raises(MaxStepsExceededError):
        run(app.run(SynapseState(thread_id="ping-pong", max_steps=10)))


def test_default_max_steps_guards_runaway():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("spin")
    async def spin(state):
        return state

    @app.router("spin")
    async def route(state):
        return "spin"

    app.set_entry_point("spin")

    with pytest.raises(MaxStepsExceededError) as excinfo:
        run(app.run(SynapseState(thread_id="spin", max_steps=20)))  # 默认上限 20

    assert excinfo.value.step_count == 20
