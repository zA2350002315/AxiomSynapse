"""tests/test_nodes.py — 节点函数核心路径单元测试。

覆盖：final_node、fan_node、verify_node、路由函数、NodeContext。
"""
import asyncio
import pytest
from unittest.mock import MagicMock, AsyncMock
from synapse_agent import SynapseState
from app.graph_runtime.nodes import (
    final_node,
    fan_node,
    verify_node,
    route_planner,
    route_llm,
    route_tool,
    route_verify,
    route_approval,
    route_fan,
)
from app.graph_runtime.context import NodeContext


# ============================================================================
# 辅助函数
# ============================================================================

def run(coro):
    """运行异步协程。"""
    return asyncio.run(coro)


def _make_state(thread_id="test", messages=None, scratchpad=None):
    """创建测试用 SynapseState。"""
    return SynapseState(
        thread_id=thread_id,
        messages=messages or [{"role": "user", "content": "test"}],
        scratchpad=scratchpad or {},
        step_count=0,
    )


def _make_ctx():
    """创建测试用 NodeContext（mock agent）。"""
    agent = MagicMock()
    agent._objective_verify = MagicMock(return_value=None)
    agent._check_anomaly = MagicMock(return_value=None)
    agent._is_transport_failure = MagicMock(return_value=False)
    agent._build_tools = MagicMock(return_value=[])
    agent._catalog_prompt = MagicMock(return_value="")
    agent._skill_directory = MagicMock(return_value="")
    agent._parallel_subrun = AsyncMock(return_value="result")
    agent.registry = MagicMock()
    agent.router = MagicMock()
    agent.saver = MagicMock()
    agent.memory = MagicMock()
    agent.graph_spec = {"nodes": [], "edges": []}
    agent.max_steps = 50
    agent.max_empty_yields = 3
    agent.max_tool_result_chars = 4000
    agent.enable_planning = True
    agent.max_replans = 2
    agent.enable_verification = True
    agent.router_fail_threshold = 3
    agent.scene_hint = ""
    agent._explore_nudge_at = 0
    agent._stream_cb_ctx = None
    agent._reasoning_cb_ctx = None
    agent._cot = False
    agent._active_model = "test-model"
    agent._tool_cache = {}
    agent._tool_cache_ttl = 30
    agent._tool_stop_locks = {}
    agent._group_failures = {}
    agent._global_group_failures = {}
    agent.active_groups = None
    agent.sensitive = set()
    agent.hitl_mode = "default"
    agent.keys = {}
    agent.graph_runtime = None
    return NodeContext.from_agent(agent)


# ============================================================================
# final_node 测试
# ============================================================================

class TestFinalNode:
    """final_node 测试。"""

    def test_final_node_basic(self):
        """测试 final_node 基本功能。"""
        state = _make_state(messages=[
            {"role": "user", "content": "test"},
            {"role": "assistant", "content": "final answer"},
        ])
        ctx = _make_ctx()
        result = run(final_node(state, ctx))
        assert result.final_output == "final answer"

    def test_final_node_with_plan_incomplete(self):
        """测试 final_node 带计划未完成提示。"""
        state = _make_state(
            messages=[{"role": "assistant", "content": "answer"}],
            scratchpad={"plan_incomplete": ["step1", "step2"]},
        )
        ctx = _make_ctx()
        result = run(final_node(state, ctx))
        assert "未被执行完成" in result.final_output
        assert "step1" in result.final_output
        assert "step2" in result.final_output

    def test_final_node_with_budget_hit(self):
        """测试 final_node 带预算上限提示。"""
        state = _make_state(
            messages=[{"role": "assistant", "content": "answer"}],
            scratchpad={"_budget_hit": True},
        )
        ctx = _make_ctx()
        result = run(final_node(state, ctx))
        assert "token 预算上限" in result.final_output

    def test_final_node_with_unverified_answer(self):
        """测试 final_node 带未验证答案提示。"""
        state = _make_state(
            messages=[{"role": "assistant", "content": "answer"}],
            scratchpad={"_unverified_answer": True},
        )
        ctx = _make_ctx()
        result = run(final_node(state, ctx))
        assert "未调用工具核实" in result.final_output


# ============================================================================
# fan_node 测试
# ============================================================================

class TestFanNode:
    """fan_node 测试。"""

    def test_fan_node_no_groups(self):
        """测试 fan_node 无并行组。"""
        state = _make_state(scratchpad={})
        ctx = _make_ctx()
        result = run(fan_node(state, ctx))
        assert "_parallel_results" not in result.scratchpad

    def test_fan_node_with_empty_groups(self):
        """测试 fan_node 带空并行组。"""
        state = _make_state(scratchpad={"parallel_groups": []})
        ctx = _make_ctx()
        result = run(fan_node(state, ctx))
        assert "_parallel_results" not in result.scratchpad


# ============================================================================
# verify_node 测试
# ============================================================================

class TestVerifyNode:
    """verify_node 测试。"""

    def test_verify_node_no_tool_call(self):
        """测试 verify_node 无工具调用。"""
        state = _make_state(scratchpad={})
        ctx = _make_ctx()
        result = run(verify_node(state, ctx))
        assert "_verify_issue" not in result.scratchpad

    def test_verify_node_failed_tool_call(self):
        """测试 verify_node 失败工具调用。"""
        state = _make_state(scratchpad={
            "last_tool_call": {"name": "test", "ok": False},
        })
        ctx = _make_ctx()
        result = run(verify_node(state, ctx))
        assert "_verify_issue" not in result.scratchpad


# ============================================================================
# 路由函数测试
# ============================================================================

class TestRouters:
    """路由函数测试。"""

    def test_route_planner_returns_string(self):
        """测试 route_planner 返回字符串。"""
        state = _make_state()
        ctx = _make_ctx()
        result = run(route_planner(state, ctx))
        assert isinstance(result, str)

    def test_route_llm_returns_string(self):
        """测试 route_llm 返回字符串。"""
        state = _make_state(scratchpad={})
        ctx = _make_ctx()
        result = run(route_llm(state, ctx, {
            "TOOL_CALL_KEY": "tool_calls",
            "FORCE_APPROVE": set(),
            "skills_lib": MagicMock(),
            "_program_route_or": MagicMock(return_value=None),
            "_approval_target": MagicMock(return_value=None),
        }))
        assert isinstance(result, str)

    def test_route_tool_returns_string(self):
        """测试 route_tool 返回字符串。"""
        state = _make_state(scratchpad={})
        ctx = _make_ctx()
        result = run(route_tool(state, ctx, {
            "_approval_target": MagicMock(return_value=None),
            "_program_route_or": MagicMock(return_value=None),
            "LAST_TOOL_CALL_KEY": "last_tool_call",
        }))
        assert isinstance(result, str)

    def test_route_verify_returns_string_or_false(self):
        """测试 route_verify 返回字符串或 False（熔断时）。"""
        state = _make_state(scratchpad={})
        ctx = _make_ctx()
        result = run(route_verify(state, ctx, verify_circuit_break=MagicMock(return_value=False)))
        assert isinstance(result, (str, bool))

    def test_route_approval_returns_string(self):
        """测试 route_approval 返回字符串。"""
        state = _make_state(scratchpad={})
        ctx = _make_ctx()
        result = run(route_approval(state, ctx))
        assert isinstance(result, str)

    def test_route_fan_returns_string(self):
        """测试 route_fan 返回字符串。"""
        state = _make_state(scratchpad={})
        ctx = _make_ctx()
        result = run(route_fan(state, ctx))
        assert isinstance(result, str)


# ============================================================================
# NodeContext 测试
# ============================================================================

class TestNodeContext:
    """NodeContext 测试。"""

    def test_from_agent_creates_context(self):
        """测试 from_agent 创建上下文。"""
        ctx = _make_ctx()
        assert ctx is not None
        assert ctx.agent is not None

    def test_sync_to_agent(self):
        """测试 sync_to_agent 同步状态。"""
        agent = MagicMock()
        agent._tool_cache = {}
        agent._tool_stop_locks = {}
        agent._group_failures = {}
        agent._global_group_failures = {}
        agent.graph_spec = {}
        ctx = NodeContext.from_agent(agent)
        ctx._tool_cache = {"key": "value"}
        ctx.sync_to_agent(agent)
        assert agent._tool_cache == {"key": "value"}

    def test_setattr_syncs_to_agent(self):
        """测试 __setattr__ 同步到 agent（仅对同步属性）。"""
        agent = MagicMock()
        agent.hitl_mode = "default"
        ctx = NodeContext.from_agent(agent)
        ctx.hitl_mode = "strict"
        assert agent.hitl_mode == "strict"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
