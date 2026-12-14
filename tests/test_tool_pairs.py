"""回归：function-calling 配对不变量（防 LLM 400 invalid_request_error）。

覆盖：
- repair_tool_pairs：并行半配对（assistant(tool_calls) 后只跟部分 tool 响应）
- repair_tool_pairs：孤立 tool 消息（前一条非 assistant(tool_calls)）
- sanitize_messages 委托 repair（丢弃孤立 assistant(tool_calls)）
- maybe_compress_budget 返回列表满足配对不变量（keep/droppable 边界不切出 orphan）
"""
import asyncio

from app.memory import session_io
from synapse_agent import SynapseState


def _invariant_ok(msgs):
    n = len(msgs)
    for i, m in enumerate(msgs):
        if m.get("role") == "assistant" and m.get("tool_calls"):
            ids = [t.get("id") for t in m["tool_calls"] if isinstance(t, dict)]
            seen = set()
            j = i + 1
            while j < n and msgs[j].get("role") == "tool" and len(seen) < len(ids):
                cid = msgs[j].get("tool_call_id")
                if ids and cid in set(ids):
                    seen.add(cid)
                j += 1
            if any(x not in seen for x in ids):
                return False
        if m.get("role") == "tool":
            prev = msgs[i - 1] if i > 0 else None
            if not (prev and prev.get("role") == "assistant" and prev.get("tool_calls")) \
                    and not (i > 0 and msgs[i - 1].get("role") == "tool"):
                return False
    return True


def test_repair_parallel_half_pair():
    """并行调用 + 审批/中断恢复：assistant(tool_calls=[A,B,C]) 后只跟 tool_A。"""
    msgs = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "do"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "A", "function": {"name": "t1", "arguments": "{}"}},
            {"id": "B", "function": {"name": "t2", "arguments": "{}"}},
            {"id": "C", "function": {"name": "t3", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "A", "content": "ok A"},
        {"role": "user", "content": "继续"},
    ]
    assert not _invariant_ok(msgs)  # 修复前违例
    out = session_io.repair_tool_pairs(msgs)
    assert _invariant_ok(out)
    # 半配对的 assistant 应被剥离 tool_calls（降级为普通 assistant 轮，内容保留）
    asst = [m for m in out if m.get("role") == "assistant"]
    assert all("tool_calls" not in m for m in asst)
    assert any(m.get("content") == "继续" or m.get("role") == "user" for m in out)


def test_repair_orphan_tool_after_system():
    """孤立 tool 消息（紧跟 system 摘要）：应被丢弃。"""
    msgs = [
        {"role": "system", "content": "早期摘要..."},
        {"role": "tool", "tool_call_id": "X", "content": "orphan"},
        {"role": "user", "content": "hi"},
    ]
    assert not _invariant_ok(msgs)
    out = session_io.repair_tool_pairs(msgs)
    assert _invariant_ok(out)
    assert not any(m.get("role") == "tool" for m in out)


def test_sanitize_drops_orphan_assistant_toolcalls():
    """sanitize_messages 应委托 repair，丢弃孤立 assistant(tool_calls)。"""
    st = SynapseState(thread_id="t", messages=[
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "Z", "function": {"name": "tz", "arguments": "{}"}}]},
    ])
    session_io.sanitize_messages(st)
    assert not any(m.get("role") == "assistant" and m.get("tool_calls") for m in st.messages)
    assert _invariant_ok(st.messages)


class _FakeRouter:
    @staticmethod
    async def chat(messages, model=None):
        return type("R", (), {"content": "摘要"})()


class _FakeAgent:
    max_context_tokens = 10  # 极小预算 -> 必然压缩
    def _active_model(self):
        return "x"
    router = _FakeRouter()


def test_maybe_compress_budget_keeps_invariant(caplog):
    """构造 keep/droppable 边界：assistant(tool_calls=[X]) 在 droppable 末尾、
    其 tool(X) 在 keep 开头 -> 修复前会产出「tool 紧跟 system」的 400，修复后应 OK。"""
    caplog.set_level("INFO", logger="synapse_agent.session_io")
    msgs = [{"role": "system", "content": "s"}]
    # 填充 body[0..8]（droppable 主体）
    for k in range(9):
        msgs.append({"role": "user", "content": f"u{k}"})
    # body[9] = assistant(tool_calls=[X])（droppable 末尾）
    msgs.append({"role": "assistant", "content": "", "tool_calls": [
        {"id": "X", "function": {"name": "tx", "arguments": "{}"}}]})
    # body[10..19] = keep：tool(X) + 9 条填充
    msgs.append({"role": "tool", "tool_call_id": "X", "content": "ok X"})
    for k in range(9):
        msgs.append({"role": "assistant", "content": f"f{k}"})
    st = SynapseState(thread_id="t", messages=list(msgs))
    out = asyncio.run(session_io.maybe_compress_budget(_FakeAgent(), st, list(msgs)))
    assert _invariant_ok(out), "maybe_compress_budget 返回列表违反配对不变量"
