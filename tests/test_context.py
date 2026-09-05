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


def test_compressor_keeps_tool_rounds_with_their_user_question():
    """tool 消息不得稀释保留轮数，也不得与提问分离（P3 审查加固）。

    修复前按 ``max_turns * 2`` 条尾部切片：当**最后一个轮**带 tool 往返时，会把
    tool 结果留下、对应的 user 提问裁掉（上下文断裂）。修复后按 user 起点配对
    裁剪——一个轮整体保留或整体归档。
    """
    comp = ContextCompressor(max_turns=1)
    messages = [{"role": "system", "content": "sys"}]
    # 第 1 轮：纯文本
    messages.append({"role": "user", "content": "u0"})
    messages.append({"role": "assistant", "content": "a0"})
    # 第 2 轮（最新轮）：user → assistant(带 tool_calls) → tool → assistant
    messages.append({"role": "user", "content": "u1"})
    messages.append({"role": "assistant", "content": "",
                     "tool_calls": [{"id": "c1", "type": "function",
                                     "function": {"name": "get_weather", "arguments": "{}"}}]})
    messages.append({"role": "tool", "tool_call_id": "c1", "content": "晴"})
    messages.append({"role": "assistant", "content": "a1"})

    state = SynapseState(thread_id="ctx-tool", messages=messages)
    run(comp(state))

    # max_turns=1 → 保留 u1 的完整轮（含 tool 往返），u0 整轮归档
    kept = [m for m in state.messages if m["role"] != "system"]
    assert kept[0]["role"] == "user" and kept[0]["content"] == "u1"
    assert [m["role"] for m in kept] == ["user", "assistant", "tool", "assistant"]
    archived = state.scratchpad["archived_messages"]
    assert [m["role"] for m in archived] == ["user", "assistant"]


def test_compressor_pairing_never_splits_tool_from_user():
    """窗口内出现 tool 消息时，保留段必然从 user 消息开始（P3 关键不变式）。"""
    comp = ContextCompressor(max_turns=2)
    messages = [{"role": "system", "content": "sys"}]
    for i in range(4):  # 4 个带 tool 往返的轮
        messages.append({"role": "user", "content": f"u{i}"})
        messages.append({"role": "assistant", "content": "",
                         "tool_calls": [{"id": f"c{i}", "type": "function",
                                         "function": {"name": "f", "arguments": "{}"}}]})
        messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": "r"})
        messages.append({"role": "assistant", "content": f"a{i}"})

    state = SynapseState(thread_id="ctx-pair", messages=messages)
    run(comp(state))

    # 保留最近 2 轮（u2 整轮 + u3 整轮），首条保留消息必须是 user
    kept = [m for m in state.messages if m["role"] != "system"]
    assert kept[0]["role"] == "user"
    assert kept[0]["content"] == "u2"
    # 无孤立 tool / assistant 在窗口开头
    assert [m["role"] for m in kept if m["role"] in ("tool", "assistant")][0] == "assistant"
    # 归档的也成轮：u0/u1 各带完整往返
    archived = state.scratchpad["archived_messages"]
    assert [m["role"] for m in archived] == [
        "user", "assistant", "tool", "assistant",
        "user", "assistant", "tool", "assistant",
    ]
