"""MCP 韧性修复离线测试（2026-09-11）：

- Bug3：call_tool 独立 wait_for 超时，异常归类为传输故障（可被死组检测命中）
- Bug1：死组自动重连（旧名注销/新工具注册/计数清零/30s 节流/并发防护/启动失败候选恢复）
- Bug5：add/remove_mcp_adapter 完整维护重连映射与故障账本
- Bug4：mcp.json 损坏留 warning 且不阻断（返回空表）
"""
import asyncio
import json
import logging
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent_engine import ToolAgent
from app.agent_engine.tools_mixin import ToolsMixin
from app.mcp_adapter import MCPRPCError, MCPToolAdapter
from synapse_agent import BaseLLMAdapter, LLMResult


def run(coro):
    return asyncio.run(coro)


class _Scripted(BaseLLMAdapter):
    model = "scripted"

    async def chat(self, messages, **kwargs):
        return LLMResult(content="ok", model=self.model)


def _agent():
    return ToolAgent(llm_adapter=_Scripted(), api_key="x", echo=False, enable_planning=False)


class FakeAdapter:
    """MCPToolAdapter 结构替身：只实现生命周期账本测试用到的面。"""

    def __init__(self, name="fake", reconnect_result=True):
        self.name = name
        self._reconnect_result = reconnect_result
        self.reconnect_calls = 0
        self.closed = False

    async def initialize(self):
        return self

    async def close(self):
        self.closed = True

    async def reconnect(self):
        self.reconnect_calls += 1
        return self._reconnect_result

    def register_to_synapse(self, registry):
        if self._reconnect_result:
            async def _fresh(**kwargs):
                return {"ok": True}
            if "fresh_tool" not in {s.name for s in registry.list_tools()}:
                registry.register(_fresh, name="fresh_tool", description="fresh",
                                  schema={}, source=self.name, priority=0)
        return ["fresh_tool"]


def _register_stale(agent, source="fake", tool="stale_tool"):
    async def _stale(**kwargs):
        return {"ok": True}
    agent.registry.register(_stale, name=tool, description="stale",
                            schema={}, source=source, priority=0)


# --------------------------------------------------------------------------
# Bug3：独立调用超时
# --------------------------------------------------------------------------

class _HangingSession:
    async def call_tool(self, name, arguments):
        await asyncio.sleep(5)
        return None


def test_call_tool_independent_timeout_classified_transport(monkeypatch):
    a = MCPToolAdapter.__new__(MCPToolAdapter)
    a.timeout = 30.0
    a.name = "fake"
    a._tools = {"slow": {"inputSchema": {}}}
    a._session = _HangingSession()

    # wait_for 口径下限 30s，测试里把实际等待压到 0.05s（验证接线与异常分类即可）
    _orig_wait_for = asyncio.wait_for

    def _fast(coro, timeout):
        return _orig_wait_for(coro, 0.05)

    monkeypatch.setattr(asyncio, "wait_for", _fast)

    with pytest.raises(MCPRPCError, match="超时") as exc:
        run(a.call_tool("slow", {}))
    # 必须能被死组分类器识别为传输层故障（命中 timeout 特征）
    assert ToolsMixin._is_transport_failure(str(exc.value)) is True


def test_closed_session_error_classified_transport():
    """重连窗口/已关闭 adapter 的调用报 transport closed，计入传输故障而非业务错误。"""
    a = MCPToolAdapter.__new__(MCPToolAdapter)
    a.timeout = 30.0
    a.name = "fake"
    a._tools = {"x": {}}
    a._session = None
    with pytest.raises(MCPRPCError):
        try:
            run(a.call_tool("x", {}))
        except MCPRPCError as e:
            assert ToolsMixin._is_transport_failure(str(e)) is True
            raise


# --------------------------------------------------------------------------
# Bug1：死组自动重连
# --------------------------------------------------------------------------

def test_dead_adapter_reconnect_recovers_and_clears_counters():
    agent = _agent()
    fa = FakeAdapter("fake", reconnect_result=True)
    _register_stale(agent)
    agent._adapter_by_source["fake"] = fa
    agent._global_group_failures["fake"] = 2
    agent._group_failures["t1"] = {"fake": 2}
    agent._adapter_last_failure["fake"] = 0  # 远古失败，节流窗口已过

    run(agent._try_reconnect_dead_adapters())

    assert fa.reconnect_calls == 1
    names = {s.name for s in agent.registry.list_tools()}
    assert "stale_tool" not in names          # 旧工具按注册表实际归属注销
    assert "fresh_tool" in names              # 新清单注册
    assert "fake" not in agent._global_group_failures
    assert agent._group_failures["t1"] == {}
    assert "fake" not in agent._adapter_last_failure
    assert fa in agent._adapters or fa.name in agent._adapter_by_source


def test_reconnect_throttled_within_30s():
    agent = _agent()
    fa = FakeAdapter("fake", reconnect_result=True)
    agent._adapter_by_source["fake"] = fa
    agent._global_group_failures["fake"] = 2
    import time
    agent._adapter_last_failure["fake"] = time.time()  # 刚刚失败 → 窗口内不重连

    run(agent._try_reconnect_dead_adapters())
    assert fa.reconnect_calls == 0


def test_failed_reconnect_keeps_dead_state():
    agent = _agent()
    fa = FakeAdapter("fake", reconnect_result=False)
    agent._adapter_start_failed["fake"] = fa
    import time
    agent._adapter_last_failure["fake"] = 0

    run(agent._try_reconnect_dead_adapters())
    assert fa.reconnect_calls == 1
    assert "fake" in agent._adapter_start_failed  # 仍留在候选里等下轮
    assert "fake" in agent._adapter_last_failure  # 节流时间戳已更新


def test_start_failed_adapter_recovers_on_later_run():
    agent = _agent()
    fa = FakeAdapter("late", reconnect_result=True)
    agent._adapter_start_failed["late"] = fa
    agent._adapter_last_failure["late"] = 0

    run(agent._try_reconnect_dead_adapters())

    assert fa.reconnect_calls == 1
    assert "late" not in agent._adapter_start_failed
    assert agent._adapter_by_source["late"] is fa
    assert "fresh_tool" in {s.name for s in agent.registry.list_tools()}


def test_local_program_does_not_wait_for_unrelated_mcp_reconnect():
    agent = _agent()
    failed = FakeAdapter("fetch", reconnect_result=False)
    agent._adapter_start_failed["fetch"] = failed
    agent._adapter_last_failure["fetch"] = 0
    agent.register_program({"id": "local-only", "nodes": [
        {"id": "done", "kind": "answer", "template": "ok"},
    ]}, persist=False)

    result = run(agent.run_program("local-only", f"local-run-{uuid.uuid4().hex}", "run"))

    assert result["reply"] == "ok"
    assert failed.reconnect_calls == 0


def test_agent_run_does_not_wait_for_inactive_mcp_reconnect():
    agent = _agent()
    agent._build_graph()
    failed = FakeAdapter("fetch", reconnect_result=False)
    agent._adapter_start_failed["fetch"] = failed
    agent._adapter_last_failure["fetch"] = 0

    run(agent.run(f"local-agent-{uuid.uuid4().hex}", "hello"))

    assert failed.reconnect_calls == 0


def test_agent_run_reconnects_an_active_mcp_group():
    agent = _agent()
    agent._build_graph()
    agent.set_active_groups(["fetch"])
    failed = FakeAdapter("fetch", reconnect_result=False)
    agent._adapter_start_failed["fetch"] = failed
    agent._adapter_last_failure["fetch"] = 0

    run(agent.run(f"fetch-agent-{uuid.uuid4().hex}", "hello"))

    assert failed.reconnect_calls == 1


def test_reconnect_concurrency_guard(monkeypatch):
    """另一会话正在重连时，本次 run 不重复尝试。"""
    agent = _agent()
    fa = FakeAdapter("fake", reconnect_result=True)
    agent._adapter_by_source["fake"] = fa
    agent._global_group_failures["fake"] = 2
    agent._adapter_last_failure["fake"] = 0
    agent._adapter_reconnecting.add("fake")  # 模拟并发占用

    run(agent._try_reconnect_dead_adapters())
    assert fa.reconnect_calls == 0


# --------------------------------------------------------------------------
# Bug5：热挂载/卸载的账本完整性
# --------------------------------------------------------------------------

def test_add_mcp_adapter_maintains_maps_and_clears_stale_counters():
    agent = _agent()
    # 同名旧 server 残留的故障计数
    agent._global_group_failures["custom-x"] = 2
    agent._group_failures["t1"] = {"custom-x": 2}
    agent._adapter_last_failure["custom-x"] = 123
    fa = FakeAdapter("custom-x", reconnect_result=True)

    names = run(agent.add_mcp_adapter(fa))

    assert names == ["fresh_tool"]
    assert agent._adapter_by_source["custom-x"] is fa
    assert fa in agent._adapters
    assert "custom-x" not in agent._global_group_failures
    assert "custom-x" not in agent._group_failures["t1"]
    assert "custom-x" not in agent._adapter_last_failure


def test_remove_mcp_adapter_cleans_all_bookkeeping():
    agent = _agent()
    fa = FakeAdapter("fake", reconnect_result=True)
    run(agent.add_mcp_adapter(fa))
    assert "fresh_tool" in {s.name for s in agent.registry.list_tools()}

    # 制造死组计数（模拟崩溃历史）
    agent._global_group_failures["fake"] = 2
    agent._group_failures["t1"] = {"fake": 2}

    run(agent.remove_mcp_adapter("fake"))

    assert fa.closed is True
    assert "fresh_tool" not in {s.name for s in agent.registry.list_tools()}
    assert "fake" not in agent._adapter_by_source
    assert "fake" not in agent._adapter_start_failed
    assert "fake" not in agent._adapter_last_failure
    assert "fake" not in agent._global_group_failures
    assert agent._group_failures["t1"] == {}
    assert all(a is not fa for a in agent._adapters)

    # 移除后再跑恢复逻辑：不会"复活"已卸载的 server
    run(agent._try_reconnect_dead_adapters())
    assert fa.reconnect_calls == 0


# --------------------------------------------------------------------------
# Bug4：配置损坏留痕
# --------------------------------------------------------------------------

def test_corrupt_mcp_json_warns_and_returns_empty(tmp_path, caplog, monkeypatch):
    bad = tmp_path / "mcp.json"
    bad.write_text("{ broken json", encoding="utf-8")
    import app.mcp_config as mc
    monkeypatch.setattr(mc, "MCP_FILE", bad)
    # 避免空表触发旧 plugins 迁移分支
    monkeypatch.setattr(mc, "_read_legacy", lambda: {})

    caplog.set_level(logging.WARNING, logger="app.mcp_config")
    data = mc.load_mcp()
    assert data == {}
    assert any("解析失败" in r.message for r in caplog.records)


def test_missing_mcp_json_is_silent_empty(tmp_path, caplog, monkeypatch):
    import app.mcp_config as mc
    monkeypatch.setattr(mc, "MCP_FILE", tmp_path / "nope.json")
    monkeypatch.setattr(mc, "_read_legacy", lambda: {})
    caplog.set_level(logging.WARNING, logger="app.mcp_config")
    assert mc.load_mcp() == {}
    assert not caplog.records
