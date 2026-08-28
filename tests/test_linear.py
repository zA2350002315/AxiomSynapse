"""验收场景 1：基本线性流 NodeA -> NodeB -> __END__。"""
import asyncio

from synapse_agent import SynapseGraph, SynapseState


def run(coro):
    return asyncio.run(coro)


def test_basic_linear_flow():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("node_a")
    async def node_a(state):
        state.scratchpad["value"] = 42
        return state

    @app.node("node_b")
    async def node_b(state):
        state.final_output = state.scratchpad["value"] * 2
        return state

    app.set_entry_point("node_a").add_edge("node_a", "node_b")

    state = run(app.run(SynapseState(thread_id="linear-1")))

    assert state.final_output == 84
    assert state.step_count == 2
    assert state.next_node is None
    assert state.error is None


def test_sync_nodes_are_supported():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("a")
    def node_a(state):  # 同步函数同样可用
        state.scratchpad["x"] = 1
        return state

    @app.node("b")
    async def node_b(state):
        state.final_output = state.scratchpad["x"] + 1
        return state

    app.set_entry_point("a").add_edge("a", "b")

    state = run(app.run(SynapseState(thread_id="sync-ok")))
    assert state.final_output == 2


def test_dict_state_is_coerced():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("a")
    async def node_a(state):
        state.final_output = state.thread_id
        return state

    app.set_entry_point("a")

    state = run(app.run({"thread_id": "from-dict"}))
    assert isinstance(state, SynapseState)
    assert state.final_output == "from-dict"


def test_node_returning_none_keeps_mutated_state():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("a")
    async def node_a(state):
        state.final_output = "ok"
        # 不返回 state，原地修改同样生效

    app.set_entry_point("a")

    state = run(app.run(SynapseState(thread_id="none-return")))
    assert state.final_output == "ok"
