"""app/orchestration — 多智能体编排原语。

提供角色智能体（RoleAgent）和多种编排模式（Sequential/Parallel/Debate/Vote/Hierarchical）。
与现有 A2A 协议兼容，支持本地 agent 和远程 agent 的混合编排。

使用方式：
    from app.orchestration import RoleAgent, AgentRole, SequentialOrchestrator, create_orchestrator

    # 创建角色
    researcher = AgentRole(name="researcher", system_prompt="...", tools=["web_fetch"])

    # 创建编排器
    orch = SequentialOrchestrator([agent1, agent2, agent3])
    result = await orch.run("任务描述")
"""
from app.orchestration.role_agent import (
    AgentRole,
    RoleAgent,
    PREDEFINED_ROLES,
    create_role_agent,
)
from app.orchestration.orchestrator import (
    OrchestrationResult,
    SequentialOrchestrator,
    ParallelOrchestrator,
    DebateOrchestrator,
    VoteOrchestrator,
    HierarchicalOrchestrator,
    create_orchestrator,
)

__all__ = [
    # 角色
    "AgentRole",
    "RoleAgent",
    "PREDEFINED_ROLES",
    "create_role_agent",
    # 编排结果
    "OrchestrationResult",
    # 编排器
    "SequentialOrchestrator",
    "ParallelOrchestrator",
    "DebateOrchestrator",
    "VoteOrchestrator",
    "HierarchicalOrchestrator",
    # 工厂
    "create_orchestrator",
]
