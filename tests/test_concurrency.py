"""验收场景 4：异步并发 — 多个 Agent 图实例经 asyncio.gather 并发运行互不干涉。"""
import asyncio

from synapse_agent import SynapseGraph, SynapseState


def test_concurrent_runs_are_isolated_same_graph():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("ingest")
    async def ingest(state):
        await asyncio.sleep(0)  # 制造事件循环调度切换点
        state.scratchpad["tid"] = state.thread_id
        return state

    @app.node("emit")
    async def emit(state):
        await asyncio.sleep(0)
        state.final_output = state.scratchpad["tid"]
        return state

    app.set_entry_point("ingest").add_edge("ingest", "emit")

    async def run_one(i):
        return await app.run(SynapseState(thread_id=f"thread-{i}"))

    async def main():
        return await asyncio.gather(*[run_one(i) for i in range(100)])

    results = asyncio.run(main())

    assert len(results) == 100
    for i, state in enumerate(results):
        assert state.thread_id == f"thread-{i}"
        assert state.final_output == f"thread-{i}"  # 状态无串扰
        assert state.step_count == 2


def test_concurrent_different_graphs_and_max_steps():
    app_a = SynapseGraph(state_schema=SynapseState)
    app_b = SynapseGraph(state_schema=SynapseState)

    @app_a.node("a1")
    async def a1(state):
        await asyncio.sleep(0.001)
        state.final_output = "from-A"
        return state

    @app_b.node("b1")
    async def b1(state):
        await asyncio.sleep(0.001)
        state.final_output = "from-B"
        return state

    app_a.set_entry_point("a1")
    app_b.set_entry_point("b1")

    async def main():
        sa, sb = await asyncio.gather(
            app_a.run(SynapseState(thread_id="A", max_steps=5)),
            app_b.run(SynapseState(thread_id="B", max_steps=100)),
        )
        return sa, sb

    sa, sb = asyncio.run(main())
    assert sa.final_output == "from-A" and sa.step_count == 1
    assert sb.final_output == "from-B" and sb.step_count == 1
