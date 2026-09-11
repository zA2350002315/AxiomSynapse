"""扩展测试：节点级 Retry（退避重试 / 重试耗尽移交错误处理）。"""
import asyncio

from synapse_agent import SynapseGraph, SynapseState


def run(coro):
    return asyncio.run(coro)


def test_retry_recovers_after_transient_failures():
    """重试恢复 + 状态隔离（2026-09-11）：可重试异常触发 clean re-execution。

    重试语义为「快照回滚后重跑」——节点对 state 的原地副作用（scratchpad 计数、
    追加消息等）在下次 attempt 前被抹除，避免半成品状态放大污染。因此"第几次尝试"
    的判定必须用**外部计数器**（闭包变量，不受回滚影响），而非 state.scratchpad。
    """
    app = SynapseGraph(state_schema=SynapseState, retry_base_delay=0.0)
    calls = {"n": 0}  # 外部计数：框架重试的真实次数（不受 state 回滚影响）

    @app.node("flaky", max_retries=3)
    async def flaky(state):
        calls["n"] += 1
        # 模拟节点抛异常前已原地改写 state（半成品副作用）
        state.scratchpad["dirty"] = calls["n"]
        if calls["n"] < 3:
            raise ValueError("transient failure")
        state.final_output = "recovered"
        return state

    app.set_entry_point("flaky")

    state = run(app.run(SynapseState(thread_id="retry-ok")))

    assert calls["n"] == 3  # 前 2 次失败重试，第 3 次成功
    assert state.final_output == "recovered"
    # 状态隔离：失败 attempt 写下的 dirty 被回滚抹除，仅末次成功 attempt 的值存活
    assert state.scratchpad.get("dirty") == 3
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
