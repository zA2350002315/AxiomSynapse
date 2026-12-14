"""审批生命周期修复测试（2026-09-11）：

Bug1：reject 后 _deferred_calls / tool_call 等批次残留必须清理，
      否则下一轮 tool_node 会静默执行被拒批次的剩余调用。
Bug2：审批瞬态键在新轮 run 统一清理（route_approval reject + _run_impl 双保险）。
Bug3：审批挂起超时（SA_HITL__APPROVAL_TIMEOUT_S）自动作废；迟到的 approve 不放行。
Bug4：自定义 MCP 可经 sensitive_tools / sensitive_all 标记敏感工具触发审批。
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone

import pytest

from synapse_agent import (
    BaseLLMAdapter, HumanApprovalNode, LLMResult, SynapseGraph, SynapseState, ToolRegistry,
)
from synapse_agent.keys import INTERRUPT_KEY, TOOL_CALL_KEY

from app.agent_engine import ToolAgent, DEFAULT_SENSITIVE
from app.graph_runtime.nodes import route_approval
from app.services.state_schema import (
    sp,
    KEY_DEFERRED_CALLS,
    KEY_PENDING_APPROVAL_NODE,
    KEY_PROGRAM_CALL_PENDING,
)
from app.mcp.adapter import MCPToolAdapter
from app.mcp import config as mcp_config


def run(coro):
    return asyncio.run(coro)


class _Scripted(BaseLLMAdapter):
    model = "scripted"

    async def chat(self, messages, **kwargs):
        return LLMResult(content="ok", model=self.model)


def _agent():
    return ToolAgent(llm_adapter=_Scripted(), api_key="x", echo=False, enable_planning=False)


def _state(tid="t-appr"):
    return SynapseState(thread_id=tid, messages=[], max_steps=10)


def _iso_ago(seconds: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


# --------------------------------------------------------------------------
# Bug 1/2：reject 清理批次残留
# --------------------------------------------------------------------------

def test_route_approval_reject_clears_all_batch_residue():
    state = _state()
    state.error = "Human rejected (tool_approval): 别写"
    sp.set(state, TOOL_CALL_KEY, {"action": "write_file", "args": {"path": "a.txt"}})
    sp.set(state, KEY_DEFERRED_CALLS, [{"action": "http_get", "args": {"url": "http://x"}}])
    sp.set(state, KEY_PENDING_APPROVAL_NODE, "save")
    sp.set(state, KEY_PROGRAM_CALL_PENDING, True)

    nxt = run(route_approval(state, None))

    assert nxt == "__END__"
    assert sp.get(state, TOOL_CALL_KEY) is None
    assert sp.get(state, KEY_DEFERRED_CALLS) is None
    assert sp.get(state, KEY_PENDING_APPROVAL_NODE) is None
    assert sp.get(state, KEY_PROGRAM_CALL_PENDING) is None


def test_reject_end_to_end_clears_residue_via_real_graph():
    """真图链路：HumanApprovalNode(reject) → route_approval → __END__，
    验证被拒批次的 _deferred_calls / tool_call 不随 checkpoint 残留（Bug1）。"""
    app = SynapseGraph(state_schema=SynapseState)
    app.add_node("approval_node", HumanApprovalNode(task="tool_approval"))
    app.add_router("approval_node", lambda s: route_approval(s, None))
    app.set_entry_point("approval_node")

    s0 = SynapseState(thread_id="t-e2e-reject", messages=[], max_steps=5)
    pending = run(app.run(s0))
    assert sp.get(pending, INTERRUPT_KEY) is not None

    # 模拟并行批次 [write_file(审批中), http_get(暂存)]
    sp.set(pending, TOOL_CALL_KEY, {"action": "write_file", "args": {}})
    sp.set(pending, KEY_DEFERRED_CALLS, [{"action": "http_get", "args": {}}])

    final = run(app.resume(pending, decision="reject", note="别写"))

    assert final.error and "Human rejected" in final.error
    assert sp.get(final, TOOL_CALL_KEY) is None
    assert sp.get(final, KEY_DEFERRED_CALLS) is None
    assert sp.get(final, INTERRUPT_KEY) is None


def test_route_approval_approve_path_untouched():
    """无 error 时路由逻辑保持原样（程序锚点照常弹出并回到锚点节点）。"""
    state = _state()
    sp.set(state, KEY_PENDING_APPROVAL_NODE, "save")
    nxt = run(route_approval(state, None))
    assert nxt == "save"
    assert sp.get(state, KEY_PENDING_APPROVAL_NODE) is None


def test_clear_pending_approval_helper_clears_full_keyset():
    agent = _agent()
    state = _state()
    sp.set(state, INTERRUPT_KEY, {"task": "tool_approval"})
    sp.set(state, TOOL_CALL_KEY, {"action": "db_execute"})
    sp.set(state, KEY_DEFERRED_CALLS, [{"action": "x"}])
    sp.set(state, KEY_PENDING_APPROVAL_NODE, "n1")
    sp.set(state, KEY_PROGRAM_CALL_PENDING, True)
    state.tool_calls = [{"action": "x"}]

    agent._clear_pending_approval(state)

    assert sp.get(state, INTERRUPT_KEY) is None
    assert sp.get(state, TOOL_CALL_KEY) is None
    assert sp.get(state, KEY_DEFERRED_CALLS) is None
    assert sp.get(state, KEY_PENDING_APPROVAL_NODE) is None
    assert sp.get(state, KEY_PROGRAM_CALL_PENDING) is None
    assert state.tool_calls is None


# --------------------------------------------------------------------------
# Bug 3：审批超时
# --------------------------------------------------------------------------

def test_approval_age_none_without_interrupt_or_timestamp():
    agent = _agent()
    state = _state()
    assert agent._approval_age_s(state) is None
    sp.set(state, INTERRUPT_KEY, {"task": "tool_approval"})  # 旧 checkpoint 无时间戳
    assert agent._approval_age_s(state) is None


def test_approval_timeout_logic(monkeypatch):
    from app import config as cfg
    agent = _agent()
    state = _state()
    sp.set(state, INTERRUPT_KEY, {"task": "tool_approval", "requested_at": _iso_ago(600)})

    age = agent._approval_age_s(state)
    assert 590 <= age <= 620

    monkeypatch.setattr(cfg.get_config().hitl, "approval_timeout_s", 1800.0)
    assert agent._approval_timed_out(state) is False
    monkeypatch.setattr(cfg.get_config().hitl, "approval_timeout_s", 300.0)
    assert agent._approval_timed_out(state) is True
    monkeypatch.setattr(cfg.get_config().hitl, "approval_timeout_s", 0.0)
    assert agent._approval_timed_out(state) is False  # 0=关闭，永久等待
    # 坏时间戳不触发超时（宁可等待不误杀）
    sp.set(state, INTERRUPT_KEY, {"requested_at": "not-a-date"})
    assert agent._approval_timed_out(state) is False


def test_resume_expired_approval_short_circuits(monkeypatch):
    """超时后迟到的 approve 绝不放行工具：直接作废并返回错误。"""
    from app import config as cfg
    from app.agent_engine import session_io

    def _noop_persist(agent, tid, state):
        return None  # persist_session 是同步函数（内部 create_task 落盘）

    monkeypatch.setattr(session_io, "persist_session", _noop_persist)
    monkeypatch.setattr(cfg.get_config().hitl, "approval_timeout_s", 60.0)

    agent = _agent()
    agent.app = object()  # 引擎检查通过即可；超时短路路径不得真正调用图
    tid = "t-expired"
    state = _state(tid)
    sp.set(state, INTERRUPT_KEY, {
        "task": "tool_approval",
        "node": "approval_node",
        "requested_at": _iso_ago(600),
        "payload": {"tool_call": {"action": "db_insert", "args": {}}},
    })
    sp.set(state, TOOL_CALL_KEY, {"action": "db_insert", "args": {}})
    sp.set(state, KEY_DEFERRED_CALLS, [{"action": "http_get"}])
    agent.sessions[tid] = state

    out = run(agent.resume(tid, decision="approve"))

    assert "超时" in out["error"]
    assert "db_insert" in out["error"]
    assert sp.get(state, INTERRUPT_KEY) is None
    assert sp.get(state, TOOL_CALL_KEY) is None
    assert sp.get(state, KEY_DEFERRED_CALLS) is None


def test_run_while_pending_fresh_returns_pending_error(monkeypatch):
    """未超时的挂起：新消息仍被挡住（保持旧行为）。"""
    from app import config as cfg
    monkeypatch.setattr(cfg.get_config().hitl, "approval_timeout_s", 1800.0)
    agent = _agent()
    agent.app = object()
    tid = "t-fresh-pending"
    state = _state(tid)
    sp.set(state, INTERRUPT_KEY, {"task": "tool_approval", "requested_at": _iso_ago(5)})
    agent.sessions[tid] = state

    out = run(agent.run(tid, "新消息"))
    assert "挂起" in out["error"]
    assert sp.get(state, INTERRUPT_KEY) is not None  # 未被清理


# --------------------------------------------------------------------------
# Bug 4：MCP 敏感工具配置
# --------------------------------------------------------------------------

def _adapter_with_tools(name, tool_names, *, sensitive_tools=None, sensitive_all=False):
    a = MCPToolAdapter(
        command=[sys.executable, "-c", "pass"],  # 永不启动，仅测注册期元数据
        name=name,
        sensitive_tools=sensitive_tools,
        sensitive_all=sensitive_all,
    )
    a._tools = {t: {"inputSchema": {}} for t in tool_names}
    return a


def test_adapter_sensitive_tools_explicit_list():
    a = _adapter_with_tools("mydb", ["w_select", "w_insert"], sensitive_tools=["w_insert"])
    reg = ToolRegistry()
    names = a.register_to_synapse(reg)
    assert set(names) == {"w_select", "w_insert"}
    assert a.sensitive_applied == {"w_insert"}


def test_adapter_sensitive_all_expands_registered():
    a = _adapter_with_tools("mydb", ["q", "w"], sensitive_all=True)
    reg = ToolRegistry()
    assert set(a.register_to_synapse(reg)) == {"q", "w"}
    assert a.sensitive_applied == {"q", "w"}


def test_adapter_sensitive_excludes_collision_skipped():
    """与内建撞名被跳过的工具不计入 adapter 的敏感生效集（内建语义优先）。"""
    reg = ToolRegistry()

    async def _builtin(**kwargs):
        return {}

    reg.register(_builtin, name="write_file", description="b", schema={}, source=None)
    a = _adapter_with_tools("filesystem", ["write_file", "read_file"], sensitive_all=True)
    a.register_to_synapse(reg)
    assert a.sensitive_applied == {"read_file"}


def test_engine_applies_and_revokes_adapter_sensitive():
    agent = _agent()
    assert "w_insert" not in agent.sensitive

    class _Fake:
        def __init__(self):
            self.name = "mydb"
            self.sensitive_applied = {"w_insert", "write_file"}

        async def close(self):
            self.closed = True

    fa = _Fake()

    async def _tool(**kwargs):
        return {}

    agent.registry.register(_tool, name="w_insert", description="d", schema={}, source="mydb")
    agent._adapters.append(fa)
    agent._adapter_by_source["mydb"] = fa
    agent._apply_adapter_sensitive(fa)
    assert "w_insert" in agent.sensitive
    # write_file 本就是默认敏感，重复标记无副作用
    assert "write_file" in agent.sensitive

    run(agent.remove_mcp_adapter("mydb"))

    assert "w_insert" not in agent.sensitive       # 自定义贡献撤销
    assert "write_file" in DEFAULT_SENSITIVE       # 默认名单不被连接器卸载影响
    assert "write_file" in agent.sensitive
    assert "mydb" not in agent._adapter_by_source


def test_remove_preserves_sensitive_still_declared_by_other_adapter():
    agent = _agent()

    class _Fake:
        def __init__(self, name, applied):
            self.name = name
            self.sensitive_applied = set(applied)

        async def close(self):
            pass

    a1 = _Fake("db1", ["shared_write"])
    a2 = _Fake("db2", ["shared_write"])
    agent._adapters.extend([a1, a2])
    agent._adapter_by_source.update({"db1": a1, "db2": a2})
    agent.sensitive |= {"shared_write"}

    run(agent.remove_mcp_adapter("db1"))
    assert "shared_write" in agent.sensitive  # db2 仍声明
    run(agent.remove_mcp_adapter("db2"))
    assert "shared_write" not in agent.sensitive


def test_build_adapter_kwargs_passes_sensitive_config():
    kw = mcp_config.build_adapter_kwargs({
        "command": "py",
        "sensitive_tools": ["a", "b"],
        "sensitive_all": True,
    })
    assert kw["sensitive_tools"] == ["a", "b"]
    assert kw["sensitive_all"] is True
    # 未声明时不带这两个键（零行为变化）
    kw2 = mcp_config.build_adapter_kwargs({"command": "py"})
    assert "sensitive_tools" not in kw2 and "sensitive_all" not in kw2
