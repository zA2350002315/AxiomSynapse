"""验收场景 2：条件分支 + 循环纠错。

LLM Node ->（识别错误）-> Fix Node -> LLM Node ->（成功）-> __END__
"""
import asyncio

from synapse_agent import SynapseGraph, SynapseState


def run(coro):
    return asyncio.run(coro)


def test_conditional_branch_with_fix_loop():
    app = SynapseGraph(state_schema=SynapseState)
    trace = []

    @app.node("llm_reason")
    async def llm_reason(state):
        attempts = state.scratchpad.get("attempts", 0) + 1
        state.scratchpad["attempts"] = attempts
        trace.append(("llm", attempts))
        if attempts < 2:  # 前两次推理结果有误
            state.scratchpad["last_answer"] = "WRONG"
        else:
            state.final_output = {"answer": "OK", "attempts": attempts}
        return state

    @app.router("llm_reason")
    async def route_after_reason(state):
        if state.final_output:
            return "__END__"
        return "fix_node"

    @app.node("fix_node")
    async def fix_node(state):
        trace.append(("fix", state.scratchpad["attempts"]))
        state.scratchpad["fixed"] = True
        return state

    app.set_entry_point("llm_reason")
    app.add_edge("fix_node", "llm_reason")

    state = run(app.run(SynapseState(thread_id="fix-loop")))

    assert state.final_output == {"answer": "OK", "attempts": 2}
    assert state.scratchpad["attempts"] == 2
    assert state.scratchpad["fixed"] is True
    assert state.scratchpad["last_answer"] == "WRONG"
    assert trace == [("llm", 1), ("fix", 1), ("llm", 2)]
    assert state.step_count == 3


def test_router_priority_over_static_edge():
    """同一节点同时挂了 Router 与静态边时，Router 优先。"""
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("entry")
    async def entry(state):
        state.scratchpad["go"] = state.scratchpad.get("go", 0) + 1
        return state

    @app.node("left")
    async def left(state):
        state.final_output = "left"
        return state

    @app.node("right")
    async def right(state):
        state.final_output = "right"
        return state

    @app.router("entry")
    async def route(state):
        return "left" if state.scratchpad["go"] == 1 else "right"

    app.set_entry_point("entry")
    app.add_edge("entry", "right")  # 静态边被路由覆盖

    state = run(app.run(SynapseState(thread_id="router-prio")))
    assert state.final_output == "left"
