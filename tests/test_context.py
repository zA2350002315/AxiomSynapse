"""扩展测试：ContextCompressor 滑动窗口上下文裁剪。"""
import asyncio

from synapse_agent import ContextCompressor, SynapseGraph, SynapseState


def run(coro):
    return asyncio.run(coro)


def build_state(n_turns, thread_id="ctx"):
    messages = [{"role": "system", "content": "sys"}]
    for i in range(n_turns):
        messages.append({"role": "user", "content": f"u{i}"})
        messages.append({"role": "assistant", "content": f"a{i}"})
    return SynapseState(thread_id=thread_id, messages=messages)


def test_compressor_keeps_system_and_recent_window():
    comp = ContextCompressor(max_turns=3)
    state = run(comp(build_state(10)))  # 10 轮 = 20 条 + 1 条 system

    roles = [m["role"] for m in state.messages]
    assert roles == ["system"] + ["user", "assistant"] * 3

    archived = state.scratchpad["archived_messages"]
    assert len(archived) == 14  # 20 - 6
    assert archived[0]["content"] == "u0"  # 归档按时间顺序
    assert state.messages[-1]["content"] == "a9"  # 保留最新的


def test_archives_accumulate_chronologically_across_calls():
    comp = ContextCompressor(max_turns=2)
    state = build_state(5)
    run(comp(state))
    first_len = len(state.scratchpad["archived_messages"])
    assert first_len == 6  # 10 条对话 - 保留 4 条

    # 新对话追加后再次裁剪
    state.messages.append({"role": "user", "content": "u5"})
    state.messages.append({"role": "assistant", "content": "a5"})
    run(comp(state))

    archived = state.scratchpad["archived_messages"]
    assert len(archived) == 8  # 6 + 2
    assert archived[first_len]["content"] == "u3"  # 新归档接在旧归档之后，时序不破坏
    assert [m["content"] for m in state.messages] == ["sys", "u4", "a4", "u5", "a5"]


def test_max_turns_zero_keeps_only_system():
    comp = ContextCompressor(max_turns=0)
    state = run(comp(build_state(4)))
    assert [m["role"] for m in state.messages] == ["system"]
    assert len(state.scratchpad["archived_messages"]) == 8


def test_graph_integrates_compressor_before_llm_node():
    app = SynapseGraph(state_schema=SynapseState, compressor=ContextCompressor(max_turns=1))

    @app.node("llm", compress=True)
    async def llm(state):
        state.scratchpad["seen_len"] = len(state.messages)
        state.final_output = "ok"
        return state

    app.set_entry_point("llm")

    state = run(app.run(build_state(5)))

    assert state.scratchpad["seen_len"] == 3  # system + 最近 1 轮
    assert len(state.scratchpad["archived_messages"]) == 8


def test_non_compress_node_skips_compressor():
    app = SynapseGraph(state_schema=SynapseState, compressor=ContextCompressor(max_turns=1))

    @app.node("plain")
    async def plain(state):
        state.scratchpad["seen_len"] = len(state.messages)
        return state

    app.set_entry_point("plain")

    state = run(app.run(build_state(5)))
    assert state.scratchpad["seen_len"] == 11  # 未裁剪
