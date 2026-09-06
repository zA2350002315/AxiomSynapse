"""tests/test_orchestration.py — 多智能体编排原语单元测试。"""
import asyncio
import pytest
from unittest.mock import MagicMock, AsyncMock
from app.orchestration import (
    AgentRole, RoleAgent, PREDEFINED_ROLES, create_role_agent,
    OrchestrationResult, SequentialOrchestrator, ParallelOrchestrator,
    DebateOrchestrator, VoteOrchestrator, HierarchicalOrchestrator,
    create_orchestrator,
)


def run(coro):
    return asyncio.run(coro)


# ============================================================================
# 辅助函数
# ============================================================================

def _make_mock_agent(name: str, reply: str = "mock reply") -> RoleAgent:
    """创建 mock agent。"""
    role = AgentRole(name=name)
    agent = MagicMock()
    agent.run = AsyncMock(return_value={"reply": reply, "tools_used": [], "error": None})
    return RoleAgent(role, agent=agent)


# ============================================================================
# AgentRole 测试
# ============================================================================

class TestAgentRole:
    """AgentRole 测试。"""

    def test_create_role(self):
        """测试创建角色。"""
        role = AgentRole(
            name="test",
            description="test role",
            system_prompt="you are a test",
            tools=["tool1", "tool2"],
            model="gpt-4",
            temperature=0.5,
        )
        assert role.name == "test"
        assert role.description == "test role"
        assert role.system_prompt == "you are a test"
        assert role.tools == ["tool1", "tool2"]
        assert role.model == "gpt-4"
        assert role.temperature == 0.5

    def test_role_to_dict(self):
        """测试角色转字典。"""
        role = AgentRole(name="test", description="desc")
        d = role.to_dict()
        assert d["name"] == "test"
        assert d["description"] == "desc"
        assert "system_prompt" in d
        assert "tools" in d

    def test_role_from_dict(self):
        """测试从字典创建角色。"""
        d = {"name": "test", "description": "desc", "system_prompt": "test"}
        role = AgentRole.from_dict(d)
        assert role.name == "test"
        assert role.description == "desc"
        assert role.system_prompt == "test"

    def test_predefined_roles(self):
        """测试预定义角色。"""
        assert "researcher" in PREDEFINED_ROLES
        assert "coder" in PREDEFINED_ROLES
        assert "critic" in PREDEFINED_ROLES
        assert "writer" in PREDEFINED_ROLES
        assert "planner" in PREDEFINED_ROLES

        researcher = PREDEFINED_ROLES["researcher"]
        assert researcher.name == "researcher"
        assert "web_fetch" in researcher.tools


# ============================================================================
# RoleAgent 测试
# ============================================================================

class TestRoleAgent:
    """RoleAgent 测试。"""

    def test_create_local_agent(self):
        """测试创建本地 agent。"""
        role = AgentRole(name="test")
        mock_agent = MagicMock()
        agent = RoleAgent(role, agent=mock_agent)
        assert agent.name == "test"
        assert agent.is_remote is False

    def test_create_remote_agent(self):
        """测试创建远程 agent。"""
        role = AgentRole(name="test")
        agent = RoleAgent(role, a2a_url="http://localhost:8000/a2a")
        assert agent.name == "test"
        assert agent.is_remote is True

    def test_create_role_agent_helper(self):
        """测试 create_role_agent 便捷函数。"""
        agent = create_role_agent("researcher")
        assert agent.name == "researcher"
        assert agent.role.system_prompt != ""

    def test_role_agent_to_dict(self):
        """测试 RoleAgent 转字典。"""
        role = AgentRole(name="test")
        agent = RoleAgent(role, a2a_url="http://test")
        d = agent.to_dict()
        assert d["role"]["name"] == "test"
        assert d["is_remote"] is True
        assert d["a2a_url"] == "http://test"


# ============================================================================
# OrchestrationResult 测试
# ============================================================================

class TestOrchestrationResult:
    """OrchestrationResult 测试。"""

    def test_create_result(self):
        """测试创建结果。"""
        result = OrchestrationResult(mode="test")
        assert result.mode == "test"
        assert result.final_answer == ""
        assert result.agent_results == {}
        assert result.errors == []

    def test_result_to_dict(self):
        """测试结果转字典。"""
        result = OrchestrationResult(
            mode="test",
            final_answer="answer",
            agent_results={"agent1": {"reply": "test"}},
            errors=["error1"],
        )
        d = result.to_dict()
        assert d["mode"] == "test"
        assert d["final_answer"] == "answer"
        assert "agent1" in d["agent_results"]
        assert len(d["errors"]) == 1


# ============================================================================
# SequentialOrchestrator 测试
# ============================================================================

class TestSequentialOrchestrator:
    """顺序编排测试。"""

    def test_create_sequential(self):
        """测试创建顺序编排器。"""
        agents = [_make_mock_agent("a1"), _make_mock_agent("a2")]
        orch = SequentialOrchestrator(agents)
        assert len(orch.agents) == 2

    def test_sequential_run(self):
        """测试顺序编排执行。"""
        agents = [
            _make_mock_agent("a1", reply="first result"),
            _make_mock_agent("a2", reply="second result"),
        ]
        orch = SequentialOrchestrator(agents)
        result = run(orch.run("test task"))
        assert result.mode == "sequential"
        assert len(result.agent_results) == 2
        assert result.final_answer == "second result"
        assert result.metadata["completed_steps"] == 2

    def test_sequential_with_error(self):
        """测试顺序编排带错误。"""
        agent1 = _make_mock_agent("a1", reply="first")
        role2 = AgentRole(name="a2")
        agent2_mock = MagicMock()
        agent2_mock.run = AsyncMock(side_effect=RuntimeError("fail"))
        agent2 = RoleAgent(role2, agent=agent2_mock)

        orch = SequentialOrchestrator([agent1, agent2])
        result = run(orch.run("test"))
        assert len(result.errors) == 1
        assert result.metadata["completed_steps"] == 1


# ============================================================================
# ParallelOrchestrator 测试
# ============================================================================

class TestParallelOrchestrator:
    """并行编排测试。"""

    def test_create_parallel(self):
        """测试创建并行编排器。"""
        agents = [_make_mock_agent("a1"), _make_mock_agent("a2")]
        orch = ParallelOrchestrator(agents)
        assert len(orch.agents) == 2

    def test_parallel_run(self):
        """测试并行编排执行。"""
        agents = [
            _make_mock_agent("a1", reply="result1"),
            _make_mock_agent("a2", reply="result2"),
        ]
        orch = ParallelOrchestrator(agents)
        result = run(orch.run("test task"))
        assert result.mode == "parallel"
        assert len(result.agent_results) == 2
        assert "result1" in result.final_answer
        assert "result2" in result.final_answer

    def test_parallel_custom_aggregator(self):
        """测试并行编排自定义聚合器。"""
        agents = [_make_mock_agent("a1", reply="r1"), _make_mock_agent("a2", reply="r2")]

        def custom_agg(results):
            return "custom: " + " + ".join(r.get("reply", "") for r in results.values())

        orch = ParallelOrchestrator(agents, aggregator=custom_agg)
        result = run(orch.run("test"))
        assert result.final_answer.startswith("custom:")


# ============================================================================
# DebateOrchestrator 测试
# ============================================================================

class TestDebateOrchestrator:
    """辩论编排测试。"""

    def test_create_debate(self):
        """测试创建辩论编排器。"""
        pro = _make_mock_agent("pro")
        con = _make_mock_agent("con")
        orch = DebateOrchestrator(pro, con, rounds=1)
        assert orch.rounds == 1

    def test_debate_run_auto_judge(self):
        """测试辩论编排自动裁决。"""
        pro = _make_mock_agent("pro", reply="pro argument")
        con = _make_mock_agent("con", reply="con argument")
        orch = DebateOrchestrator(pro, con, rounds=1)
        result = run(orch.run("test topic"))
        assert result.mode == "debate"
        assert "辩论结束" in result.final_answer
        assert result.metadata["rounds"] == 1

    def test_debate_run_with_judge(self):
        """测试辩论编排带裁判。"""
        pro = _make_mock_agent("pro", reply="pro")
        con = _make_mock_agent("con", reply="con")
        judge = _make_mock_agent("judge", reply="pro wins")
        orch = DebateOrchestrator(pro, con, judge_agent=judge, rounds=1)
        result = run(orch.run("test"))
        assert "judge" in result.agent_results
        assert result.final_answer == "pro wins"


# ============================================================================
# VoteOrchestrator 测试
# ============================================================================

class TestVoteOrchestrator:
    """投票编排测试。"""

    def test_create_vote(self):
        """测试创建投票编排器。"""
        agents = [_make_mock_agent("a1"), _make_mock_agent("a2"), _make_mock_agent("a3")]
        orch = VoteOrchestrator(agents, options=["A", "B"])
        assert len(orch.agents) == 3
        assert orch.options == ["A", "B"]

    def test_vote_run_with_options(self):
        """测试投票编排带选项。"""
        agents = [
            _make_mock_agent("a1", reply="1"),
            _make_mock_agent("a2", reply="1"),
            _make_mock_agent("a3", reply="2"),
        ]
        orch = VoteOrchestrator(agents, options=["A", "B"])
        result = run(orch.run("test question"))
        assert result.mode == "vote"
        assert "投票结果" in result.final_answer
        assert result.metadata["agent_count"] == 3

    def test_vote_run_without_options(self):
        """测试投票编排无选项。"""
        agents = [
            _make_mock_agent("a1", reply="yes"),
            _make_mock_agent("a2", reply="yes"),
            _make_mock_agent("a3", reply="no"),
        ]
        orch = VoteOrchestrator(agents)
        result = run(orch.run("test"))
        assert "投票结果" in result.final_answer


# ============================================================================
# HierarchicalOrchestrator 测试
# ============================================================================

class TestHierarchicalOrchestrator:
    """层级编排测试。"""

    def test_create_hierarchical(self):
        """测试创建层级编排器。"""
        manager = _make_mock_agent("manager")
        workers = [_make_mock_agent("w1"), _make_mock_agent("w2")]
        orch = HierarchicalOrchestrator(manager, workers)
        assert orch.manager.name == "manager"
        assert len(orch.workers) == 2

    def test_hierarchical_run(self):
        """测试层级编排执行。"""
        manager = _make_mock_agent("manager", reply="1. subtask1\n2. subtask2")
        workers = [_make_mock_agent("w1", reply="w1 result"), _make_mock_agent("w2", reply="w2 result")]
        orch = HierarchicalOrchestrator(manager, workers)
        result = run(orch.run("test task"))
        assert result.mode == "hierarchical"
        assert "manager_decompose" in result.agent_results
        assert "manager_summarize" in result.agent_results
        assert result.metadata["subtask_count"] >= 1


# ============================================================================
# create_orchestrator 工厂测试
# ============================================================================

class TestCreateOrchestrator:
    """编排器工厂测试。"""

    def test_create_sequential(self):
        """测试创建顺序编排器。"""
        agents = [_make_mock_agent("a1")]
        orch = create_orchestrator("sequential", agents)
        assert isinstance(orch, SequentialOrchestrator)

    def test_create_parallel(self):
        """测试创建并行编排器。"""
        agents = [_make_mock_agent("a1")]
        orch = create_orchestrator("parallel", agents)
        assert isinstance(orch, ParallelOrchestrator)

    def test_create_debate(self):
        """测试创建辩论编排器。"""
        agents = [_make_mock_agent("pro"), _make_mock_agent("con")]
        orch = create_orchestrator("debate", agents)
        assert isinstance(orch, DebateOrchestrator)

    def test_create_vote(self):
        """测试创建投票编排器。"""
        agents = [_make_mock_agent("a1"), _make_mock_agent("a2")]
        orch = create_orchestrator("vote", agents)
        assert isinstance(orch, VoteOrchestrator)

    def test_create_hierarchical(self):
        """测试创建层级编排器。"""
        agents = [_make_mock_agent("manager"), _make_mock_agent("w1")]
        orch = create_orchestrator("hierarchical", agents)
        assert isinstance(orch, HierarchicalOrchestrator)

    def test_create_unknown_mode_raises(self):
        """测试创建未知模式抛出异常。"""
        with pytest.raises(ValueError):
            create_orchestrator("unknown", [])


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
