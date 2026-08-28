"""扩展测试：Hooks（on_node_start / on_node_end）与注册校验。"""
import asyncio

import pytest

from synapse_agent import EdgeConflictError, NodeNotFoundError, SynapseError, SynapseGraph, SynapseState


def run(coro):
    return asyncio.run(coro)


def test_hooks_fire_in_order():
    app = SynapseGraph(state_schema=SynapseState)
    events = []

    @app.node("a")
    async def node_a(state):
        state.scratchpad["x"] = 1
        return state

    @app.node("b")
    async def node_b(state):
        state.final_output = 2
        return state

    @app.on_node_start
    async def log_start(node, state):
        events.append(("start", node, state.step_count))

    @app.on_node_end
    def log_end(node, state):  # 同步钩子同样可用
        events.append(("end", node, state.step_count))

    app.set_entry_point("a").add_edge("a", "b")
    run(app.run(SynapseState(thread_id="hooks")))

    assert events == [
        ("start", "a", 0),
        ("end", "a", 1),
        ("start", "b", 1),
        ("end", "b", 2),
    ]


def test_hooks_support_checkpointing():
    """钩子可用作 Checkpointing：把每步结束后的状态快照存入列表。"""
    app = SynapseGraph(state_schema=SynapseState)
    checkpoints = []

    @app.node("a")
    async def node_a(state):
        state.scratchpad["step"] = "a"
        return state

    @app.on_node_end
    def checkpoint(node, state):
        checkpoints.append((node, state.model_copy(deep=True)))  # 深拷贝快照

    app.set_entry_point("a")
    run(app.run(SynapseState(thread_id="ckpt")))

    assert len(checkpoints) == 1
    assert checkpoints[0][0] == "a"
    assert checkpoints[0][1].scratchpad["step"] == "a"


def test_unknown_entry_point_raises():
    app = SynapseGraph(state_schema=SynapseState)
    with pytest.raises(NodeNotFoundError):
        app.set_entry_point("ghost")


def test_duplicate_node_raises():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("a")
    async def a(state):
        return state

    with pytest.raises(SynapseError):

        @app.node("a")
        async def a_again(state):
            return state


def test_conflicting_static_edge_raises():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("a")
    async def a(state):
        return state

    @app.node("b")
    async def b(state):
        return state

    @app.node("c")
    async def c(state):
        return state

    app.add_edge("a", "b")
    with pytest.raises(EdgeConflictError):
        app.add_edge("a", "c")


def test_router_to_unknown_node_raises_at_run():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("a")
    async def a(state):
        return state

    @app.router("a")
    async def route(state):
        return "ghost"  # 目标节点不存在

    app.set_entry_point("a")
    with pytest.raises(NodeNotFoundError):
        run(app.run(SynapseState(thread_id="bad-router")))


def test_run_without_entry_point_raises():
    app = SynapseGraph(state_schema=SynapseState)
    with pytest.raises(SynapseError):
        run(app.run(SynapseState(thread_id="no-entry")))
