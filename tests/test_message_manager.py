"""tests/test_message_manager.py — 长会话消息条数硬上限 + 自动摘要。"""
import asyncio
from types import SimpleNamespace

from app.agent_engine import message_manager as mm


class _FakeRouter:
    """假 LLM 路由：返回固定摘要文本，可配置失败。"""

    def __init__(self, content: str = "这是早期对话的摘要。", fail: bool = False):
        self.content = content
        self.fail = fail
        self.calls = []

    async def chat(self, messages, model=None, **kw):
        self.calls.append((messages, model))
        if self.fail:
            raise RuntimeError("llm down")
        return SimpleNamespace(content=self.content)


def _make_agent(router=None):
    agent = SimpleNamespace()
    agent.router = router or _FakeRouter()
    agent._active_model = lambda: "deepseek-v4"
    return agent


def _build_messages(n: int, with_system: bool = True):
    msgs = []
    if with_system:
        msgs.append({"role": "system", "content": "你是助手"})
    for i in range(n):
        msgs.append({"role": "user", "content": f"问题{i}"})
        msgs.append({"role": "assistant", "content": f"回答{i}"})
    return msgs


def test_under_threshold_no_change(monkeypatch):
    monkeypatch.setenv("SA_MAX_MESSAGES", "200")
    monkeypatch.setenv("SA_SUMMARY_THRESHOLD", "150")
    agent = _make_agent()
    state = SimpleNamespace(messages=_build_messages(10))  # 1 system + 20 = 21
    before = len(state.messages)
    stats = asyncio.run(mm.enforce_message_cap(agent, state))
    assert stats["action"] == "none"
    assert len(state.messages) == before


def test_summary_triggers_and_system_preserved(monkeypatch):
    monkeypatch.setenv("SA_MAX_MESSAGES", "200")
    monkeypatch.setenv("SA_SUMMARY_THRESHOLD", "10")
    monkeypatch.setenv("SA_AUTO_SUMMARY", "1")
    router = _FakeRouter(content="早期对话摘要")
    agent = _make_agent(router)
    state = SimpleNamespace(messages=_build_messages(20))  # 1 + 40 = 41
    n_before = len(state.messages)
    stats = asyncio.run(mm.enforce_message_cap(agent, state))
    assert stats["action"] == "summary"
    # 摘要消息存在
    assert any(
        m.get("role") == "system"
        and str(m.get("content", "")).startswith(mm.SUMMARY_PREFIX)
        for m in state.messages
    )
    # 原始系统提示始终保留
    assert any(
        m.get("role") == "system" and "你是助手" in str(m.get("content", ""))
        for m in state.messages
    )
    # 条数确实减少
    assert len(state.messages) < n_before
    # LLM 被调用一次
    assert len(router.calls) == 1


def test_hard_trim_keeps_system_and_recent(monkeypatch):
    monkeypatch.setenv("SA_MAX_MESSAGES", "30")
    monkeypatch.setenv("SA_SUMMARY_THRESHOLD", "10")
    agent = _make_agent()
    state = SimpleNamespace(messages=_build_messages(50))  # 1 + 100 = 101
    stats = asyncio.run(mm.enforce_message_cap(agent, state))
    assert stats["action"] == "hard_trim"
    # 系统提示保留
    assert any("你是助手" in str(m.get("content", "")) for m in state.messages)
    # 条数被压到硬上限以内
    assert len(state.messages) <= 30
    # 最近消息保留（最后一条应为 assistant 回答49）
    assert state.messages[-1]["content"] == "回答49"


def test_llm_failure_falls_back_without_crash(monkeypatch):
    monkeypatch.setenv("SA_MAX_MESSAGES", "200")
    monkeypatch.setenv("SA_SUMMARY_THRESHOLD", "10")
    router = _FakeRouter(fail=True)
    agent = _make_agent(router)
    state = SimpleNamespace(messages=_build_messages(20))
    stats = asyncio.run(mm.enforce_message_cap(agent, state))
    # 降级为拼接摘要，不崩溃
    assert stats["action"] == "summary"
    assert any(
        str(m.get("content", "")).startswith(mm.SUMMARY_PREFIX) for m in state.messages
    )


def test_auto_summary_disabled_no_llm(monkeypatch):
    monkeypatch.setenv("SA_MAX_MESSAGES", "200")
    monkeypatch.setenv("SA_SUMMARY_THRESHOLD", "10")
    monkeypatch.setenv("SA_AUTO_SUMMARY", "0")
    router = _FakeRouter()
    agent = _make_agent(router)
    state = SimpleNamespace(messages=_build_messages(20))
    n_before = len(state.messages)
    stats = asyncio.run(mm.enforce_message_cap(agent, state))
    # 未超硬上限且关闭摘要 → 不动，且不调用 LLM
    assert stats["action"] == "none"
    assert len(state.messages) == n_before
    assert router.calls == []


def test_reentrancy_flag_blocks_summary(monkeypatch):
    monkeypatch.setenv("SA_MAX_MESSAGES", "200")
    monkeypatch.setenv("SA_SUMMARY_THRESHOLD", "10")
    router = _FakeRouter()
    agent = _make_agent(router)
    state = SimpleNamespace(messages=_build_messages(20))
    agent._msg_cap_busy = True  # 摘要进行中标记
    stats = asyncio.run(mm.enforce_message_cap(agent, state))
    assert stats["action"] == "none"
    assert router.calls == []
