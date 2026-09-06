"""
示例 3：多智能体编排

演示如何使用 AxiomSynapse 的多智能体编排功能，包括顺序、并行、辩论、投票和层级编排。
"""
import asyncio
from app.agent_engine import ToolAgent
from app.orchestration import (
    AgentRole, RoleAgent, create_role_agent,
    SequentialOrchestrator, ParallelOrchestrator,
    DebateOrchestrator, VoteOrchestrator, HierarchicalOrchestrator,
    create_orchestrator,
)


def create_mock_agent(name: str, reply: str) -> RoleAgent:
    """创建模拟 Agent（用于演示）。"""
    role = AgentRole(name=name)
    agent = ToolAgent()
    # 模拟 agent.run 方法返回固定回复
    original_run = agent.run

    async def mock_run(thread_id, message, **kwargs):
        return {
            "reply": f"[{name}] {reply}",
            "tools_used": [],
            "error": None,
            "steps": 1,
            "tokens": 50,
            "cost": 0.001,
        }

    agent.run = mock_run
    return RoleAgent(role, agent=agent)


async def main():
    # 创建模拟 Agent
    researcher = create_mock_agent("researcher", "研究表明，人工智能将在未来 10 年深刻改变社会。")
    coder = create_mock_agent("coder", "从技术角度看，AI 的核心是机器学习和深度学习。")
    critic = create_mock_agent("critic", "但我们也需要关注 AI 的伦理问题和就业影响。")
    writer = create_mock_agent("writer", "让我们用生动的语言来描述这个话题。")
    planner = create_mock_agent("planner", "我们可以分三个步骤来分析这个问题。")

    # 1. 顺序编排
    print("=" * 60)
    print("1. 顺序编排（Sequential）")
    print("=" * 60)
    orch = SequentialOrchestrator([researcher, coder, writer])
    result = await orch.run("请分析人工智能的影响")
    print("最终答案:", result.final_answer)
    print("完成步骤:", result.metadata["completed_steps"])
    print()

    # 2. 并行编排
    print("=" * 60)
    print("2. 并行编排（Parallel）")
    print("=" * 60)
    orch = ParallelOrchestrator([researcher, coder, critic])
    result = await orch.run("请从不同角度分析人工智能")
    print("聚合结果（前 200 字）:", result.final_answer[:200], "...")
    print("Agent 数量:", result.metadata["agent_count"])
    print()

    # 3. 辩论编排
    print("=" * 60)
    print("3. 辩论编排（Debate）")
    print("=" * 60)
    pro = create_mock_agent("pro", "人工智能利大于弊，它将提高生产力，改善生活质量。")
    con = create_mock_agent("con", "人工智能弊大于利，它可能导致大规模失业和隐私问题。")
    judge = create_mock_agent("judge", "经过审慎评估，我认为正方观点更有说服力。")
    orch = DebateOrchestrator(pro, con, judge_agent=judge, rounds=1)
    result = await orch.run("人工智能是否利大于弊？")
    print("辩论结果:", result.final_answer)
    print()

    # 4. 投票编排
    print("=" * 60)
    print("4. 投票编排（Vote）")
    print("=" * 60)
    agents = [researcher, coder, critic, writer, planner]
    orch = VoteOrchestrator(agents, options=["方案A", "方案B", "方案C"])
    result = await orch.run("我们应该选择哪个技术方案？")
    print("投票结果:", result.final_answer)
    print("各 Agent 投票:", result.metadata["votes"])
    print()

    # 5. 层级编排
    print("=" * 60)
    print("5. 层级编排（Hierarchical）")
    print("=" * 60)
    manager = planner
    workers = [researcher, coder, writer]
    orch = HierarchicalOrchestrator(manager, workers, max_subtasks=3)
    result = await orch.run("开发一个智能客服系统")
    print("最终答案:", result.final_answer[:200], "...")
    print("子任务数量:", result.metadata["subtask_count"])
    print()

    # 6. 使用工厂函数
    print("=" * 60)
    print("6. 使用工厂函数创建编排器")
    print("=" * 60)
    orch = create_orchestrator("parallel", [researcher, coder, critic])
    result = await orch.run("工厂函数测试")
    print("编排模式:", result.mode)
    print("完成!")


if __name__ == "__main__":
    asyncio.run(main())
