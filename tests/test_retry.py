"""扩展测试：节点级 Retry（退避重试 / 重试耗尽移交错误处理）。"""
import asyncio

from synapse_agent import SynapseGraph, SynapseState


def run(coro):
    return asyncio.run(coro)


def test_retry_recovers_after_transient_failures():
    app = SynapseGraph(state_schema=SynapseState, retry_base_delay=0.0)

    @app.node("flaky", max_retries=3)
    async def flaky(state):
        n = state.scratchpad.get("n", 0) + 1
        state.scratchpad["n"] = n
        if n < 3:
            raise ValueError("transient failure")
        state.final_output = "recovered"
        return state

    app.set_entry_point("flaky")

    state = run(app.run(SynapseState(thread_id="retry-ok")))

    assert state.final_output == "recovered"
    assert state.scratchpad["n"] == 3  # 初始 1 次 + 重试 2 次
    assert state.error is None


def test_retry_exhaustion_writes_error_and_routes_to_safety_node():
    app = SynapseGraph(state_schema=SynapseState, retry_base_delay=0.0)

    @app.node("risky", max_retries=2)
    async def risky(state):
        raise RuntimeError("boom")

    @app.router("risky")
    async def route(state):
        return "safe_node" if state.error else "__END__"

    @app.node("safe_node")
    async def safe_node(state):
        state.final_output = {"fallback": True, "error": state.error}
        return state

    app.set_entry_point("risky")

    state = run(app.run(SynapseState(thread_id="retry-fail")))

    assert state.final_output["fallback"] is True
    assert "RuntimeError: boom" in state.final_output["error"]
    assert state.error.startswith("[risky]")
    assert state.step_count == 2  # risky（重试耗尽）+ safe_node


def test_node_without_retry_fails_fast_into_error():
    app = SynapseGraph(state_schema=SynapseState, retry_base_delay=0.0)

    @app.node("brittle")  # max_retries 默认 0
    async def brittle(state):
        raise ValueError("hard fail")

    app.set_entry_point("brittle")

    state = run(app.run(SynapseState(thread_id="no-retry")))

    assert state.error is not None
    assert "ValueError: hard fail" in state.error
    assert state.step_count == 1
