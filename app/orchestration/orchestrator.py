"""app/orchestration/orchestrator.py — 多智能体编排器。

Orchestrator：编排模式（Sequential/Parallel/Debate/Vote/Hierarchical）。
支持本地 agent 和远程 A2A agent 的混合编排。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.orchestration.role_agent import RoleAgent, AgentRole

logger = logging.getLogger("synapse_agent.orchestration")


# ============================================================================
# 编排结果
# ============================================================================

@dataclass
class OrchestrationResult:
    """编排结果。"""
    mode: str  # 编排模式
    final_answer: str = ""  # 最终答案
    agent_results: Dict[str, Dict[str, Any]] = field(default_factory=dict)  # 各 agent 的结果
    errors: List[str] = field(default_factory=list)  # 错误列表
    metadata: Dict[str, Any] = field(default_factory=dict)  # 元数据

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "final_answer": self.final_answer,
            "agent_results": self.agent_results,
            "errors": self.errors,
            "metadata": self.metadata,
        }


# ============================================================================
# 顺序编排
# ============================================================================

class SequentialOrchestrator:
    """顺序编排：A→B→C 顺序执行，每个 agent 的输出作为下一个 agent 的输入。"""

    def __init__(self, agents: List[RoleAgent]):
        """初始化顺序编排器。

        Args:
            agents: 按执行顺序排列的 agent 列表
        """
        self.agents = agents

    async def run(
        self,
        message: str,
        *,
        thread_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> OrchestrationResult:
        """执行顺序编排。

        Args:
            message: 初始消息
            thread_id: 会话 ID
            context: 上下文数据

        Returns:
            编排结果
        """
        result = OrchestrationResult(mode="sequential")
        current_message = message

        for i, agent in enumerate(self.agents):
            try:
                logger.info(f"[sequential] step {i+1}/{len(self.agents)}: {agent.name}")
                agent_result = await agent.run(
                    current_message,
                    thread_id=f"{thread_id or 'orch'}_{agent.name}_{i}",
                    context=context,
                )
                result.agent_results[agent.name] = agent_result

                if agent_result.get("error"):
                    result.errors.append(f"{agent.name}: {agent_result['error']}")
                    break

                # 下一个 agent 的输入是当前 agent 的输出
                current_message = agent_result.get("reply", current_message)
                result.final_answer = current_message

            except Exception as exc:
                result.errors.append(f"{agent.name}: {type(exc).__name__}: {exc}")
                logger.error(f"[sequential] agent {agent.name} failed: {exc}")
                break

        result.metadata["steps"] = len(self.agents)
        result.metadata["completed_steps"] = len(result.agent_results)
        return result


# ============================================================================
# 并行编排
# ============================================================================

class ParallelOrchestrator:
    """并行编排：A/B/C 并行执行，结果汇聚。"""

    def __init__(
        self,
        agents: List[RoleAgent],
        *,
        aggregator: Optional[Callable[[Dict[str, Dict[str, Any]]], str]] = None,
    ):
        """初始化并行编排器。

        Args:
            agents: 并行执行的 agent 列表
            aggregator: 结果聚合函数（输入：各 agent 结果字典，输出：聚合后的答案）
        """
        self.agents = agents
        self._aggregator = aggregator or self._default_aggregator

    async def run(
        self,
        message: str,
        *,
        thread_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> OrchestrationResult:
        """执行并行编排。

        Args:
            message: 输入消息（所有 agent 接收相同的消息）
            thread_id: 会话 ID
            context: 上下文数据

        Returns:
            编排结果
        """
        result = OrchestrationResult(mode="parallel")

        # 并行执行所有 agent
        tasks = [
            agent.run(
                message,
                thread_id=f"{thread_id or 'orch'}_{agent.name}",
                context=context,
            )
            for agent in self.agents
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for agent, agent_result in zip(self.agents, results):
            if isinstance(agent_result, Exception):
                result.errors.append(f"{agent.name}: {type(agent_result).__name__}: {agent_result}")
                result.agent_results[agent.name] = {"error": str(agent_result)}
            else:
                result.agent_results[agent.name] = agent_result
                if agent_result.get("error"):
                    result.errors.append(f"{agent.name}: {agent_result['error']}")

        # 聚合结果
        result.final_answer = self._aggregator(result.agent_results)

        result.metadata["agent_count"] = len(self.agents)
        result.metadata["success_count"] = sum(
            1 for r in result.agent_results.values() if not r.get("error")
        )
        return result

    @staticmethod
    def _default_aggregator(results: Dict[str, Dict[str, Any]]) -> str:
        """默认结果聚合：拼接所有 agent 的答案。"""
        parts = []
        for name, result in results.items():
            reply = result.get("reply", "")
            if reply:
                parts.append(f"## {name}\n{reply}")
        return "\n\n".join(parts) if parts else "（无结果）"


# ============================================================================
# 辩论编排
# ============================================================================

class DebateOrchestrator:
    """辩论编排：A/B 辩论，裁判裁决。"""

    def __init__(
        self,
        pro_agent: RoleAgent,
        con_agent: RoleAgent,
        judge_agent: Optional[RoleAgent] = None,
        *,
        rounds: int = 2,
    ):
        """初始化辩论编排器。

        Args:
            pro_agent: 正方 agent
            con_agent: 反方 agent
            judge_agent: 裁判 agent（None=自动裁决，基于论据长度和相关性）
            rounds: 辩论轮数
        """
        self.pro_agent = pro_agent
        self.con_agent = con_agent
        self.judge_agent = judge_agent
        self.rounds = rounds

    async def run(
        self,
        topic: str,
        *,
        thread_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> OrchestrationResult:
        """执行辩论编排。

        Args:
            topic: 辩论主题
            thread_id: 会话 ID
            context: 上下文数据

        Returns:
            编排结果
        """
        result = OrchestrationResult(mode="debate")
        debate_history = []

        pro_prompt = f"请针对以下主题提出正方观点：{topic}"
        con_prompt = f"请针对以下主题提出反方观点：{topic}"

        for round_num in range(self.rounds):
            # 正方发言
            pro_result = await self.pro_agent.run(
                pro_prompt if round_num == 0 else f"请继续辩论，回应反方观点：{debate_history[-1] if debate_history else ''}",
                thread_id=f"{thread_id or 'debate'}_pro_{round_num}",
                context=context,
            )
            result.agent_results[f"pro_round_{round_num}"] = pro_result
            pro_reply = pro_result.get("reply", "")
            debate_history.append(f"[正方] {pro_reply}")

            # 反方发言
            con_result = await self.con_agent.run(
                con_prompt if round_num == 0 else f"请继续辩论，回应正方观点：{pro_reply}",
                thread_id=f"{thread_id or 'debate'}_con_{round_num}",
                context=context,
            )
            result.agent_results[f"con_round_{round_num}"] = con_result
            con_reply = con_result.get("reply", "")
            debate_history.append(f"[反方] {con_reply}")

        # 裁判裁决
        if self.judge_agent:
            judge_prompt = f"请对以下辩论进行裁决，给出获胜方和理由：\n\n" + "\n\n".join(debate_history)
            judge_result = await self.judge_agent.run(
                judge_prompt,
                thread_id=f"{thread_id or 'debate'}_judge",
                context=context,
            )
            result.agent_results["judge"] = judge_result
            result.final_answer = judge_result.get("reply", "")
        else:
            # 自动裁决：基于论据长度
            pro_total = sum(len(r.get("reply", "")) for k, r in result.agent_results.items() if k.startswith("pro_"))
            con_total = sum(len(r.get("reply", "")) for k, r in result.agent_results.items() if k.startswith("con_"))
            winner = "正方" if pro_total >= con_total else "反方"
            result.final_answer = f"辩论结束，{winner}获胜（基于论据长度自动裁决）。\n\n" + "\n\n".join(debate_history)

        result.metadata["rounds"] = self.rounds
        result.metadata["has_judge"] = self.judge_agent is not None
        return result


# ============================================================================
# 投票编排
# ============================================================================

class VoteOrchestrator:
    """投票编排：A/B/C 投票，多数决。"""

    def __init__(
        self,
        agents: List[RoleAgent],
        *,
        options: Optional[List[str]] = None,
        majority_threshold: float = 0.5,
    ):
        """初始化投票编排器。

        Args:
            agents: 投票 agent 列表
            options: 投票选项（None=让 agent 自由回答）
            majority_threshold: 多数决阈值（0.5=简单多数）
        """
        self.agents = agents
        self.options = options
        self.majority_threshold = majority_threshold

    async def run(
        self,
        question: str,
        *,
        thread_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> OrchestrationResult:
        """执行投票编排。

        Args:
            question: 投票问题
            thread_id: 会话 ID
            context: 上下文数据

        Returns:
            编排结果
        """
        result = OrchestrationResult(mode="vote")
        votes = {}

        # 构建投票提示
        if self.options:
            options_text = "\n".join(f"{i+1}. {opt}" for i, opt in enumerate(self.options))
            vote_prompt = f"请对以下问题投票，只能选择一个选项：\n\n问题：{question}\n\n选项：\n{options_text}\n\n请直接回答选项编号或名称。"
        else:
            vote_prompt = f"请对以下问题给出你的观点：\n\n{question}"

        # 并行投票
        tasks = [
            agent.run(
                vote_prompt,
                thread_id=f"{thread_id or 'vote'}_{agent.name}",
                context=context,
            )
            for agent in self.agents
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for agent, agent_result in zip(self.agents, results):
            if isinstance(agent_result, Exception):
                result.errors.append(f"{agent.name}: {type(agent_result).__name__}: {agent_result}")
                continue
            result.agent_results[agent.name] = agent_result
            vote = agent_result.get("reply", "").strip()
            votes[agent.name] = vote

        # 统计投票
        if self.options:
            vote_counts = {opt: 0 for opt in self.options}
            for vote in votes.values():
                for opt in self.options:
                    if opt in vote or str(self.options.index(opt) + 1) in vote:
                        vote_counts[opt] += 1
                        break
            winner = max(vote_counts, key=vote_counts.get)
            majority = vote_counts[winner] / len(self.agents) >= self.majority_threshold
            result.final_answer = f"投票结果：{winner}（{vote_counts[winner]}/{len(self.agents)}票，{'达到' if majority else '未达到'}多数决阈值）"
        else:
            # 自由回答：统计最常见的答案
            from collections import Counter
            vote_counts = Counter(votes.values())
            winner = vote_counts.most_common(1)[0][0] if vote_counts else ""
            result.final_answer = f"投票结果：{winner}（{vote_counts.get(winner, 0)}/{len(self.agents)}票）"

        result.metadata["agent_count"] = len(self.agents)
        result.metadata["votes"] = votes
        result.metadata["options"] = self.options
        return result


# ============================================================================
# 层级编排
# ============================================================================

class HierarchicalOrchestrator:
    """层级编排：Manager→Worker 层级管理。"""

    def __init__(
        self,
        manager: RoleAgent,
        workers: List[RoleAgent],
        *,
        max_subtasks: int = 5,
    ):
        """初始化层级编排器。

        Args:
            manager: 管理者 agent（负责任务分解和结果汇总）
            workers: 工作者 agent 列表（负责执行子任务）
            max_subtasks: 最大子任务数
        """
        self.manager = manager
        self.workers = workers
        self.max_subtasks = max_subtasks

    async def run(
        self,
        task: str,
        *,
        thread_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> OrchestrationResult:
        """执行层级编排。

        Args:
            task: 总任务
            thread_id: 会话 ID
            context: 上下文数据

        Returns:
            编排结果
        """
        result = OrchestrationResult(mode="hierarchical")

        # 1. Manager 分解任务
        decompose_prompt = (
            f"请将以下任务分解为可执行的子任务（最多{self.max_subtasks}个），"
            f"每个子任务一行，格式为：子任务编号. 子任务描述\n\n任务：{task}"
        )
        manager_result = await self.manager.run(
            decompose_prompt,
            thread_id=f"{thread_id or 'hier'}_manager_decompose",
            context=context,
        )
        result.agent_results["manager_decompose"] = manager_result

        # 解析子任务（简单解析：按行分割）
        subtasks = []
        for line in manager_result.get("reply", "").split("\n"):
            line = line.strip()
            if line and (line[0].isdigit() or line.startswith("-")):
                subtasks.append(line.lstrip("0123456789.- "))
        if not subtasks:
            subtasks = [task]

        # 2. 分配子任务给 workers（轮询分配）
        worker_results = {}
        for i, subtask in enumerate(subtasks):
            worker = self.workers[i % len(self.workers)]
            try:
                worker_result = await worker.run(
                    subtask,
                    thread_id=f"{thread_id or 'hier'}_worker_{worker.name}_{i}",
                    context=context,
                )
                worker_results[f"{worker.name}_{i}"] = worker_result
                result.agent_results[f"worker_{worker.name}_{i}"] = worker_result
            except Exception as exc:
                result.errors.append(f"worker {worker.name}: {exc}")

        # 3. Manager 汇总结果
        results_text = "\n\n".join(
            f"## 子任务 {i+1}: {subtask}\n{worker_results.get(f'{self.workers[i % len(self.workers)].name}_{i}', {}).get('reply', '（无结果）')}"
            for i, subtask in enumerate(subtasks)
        )
        summarize_prompt = f"请汇总以下子任务的执行结果，给出最终答案：\n\n总任务：{task}\n\n子任务结果：\n{results_text}"
        final_result = await self.manager.run(
            summarize_prompt,
            thread_id=f"{thread_id or 'hier'}_manager_summarize",
            context=context,
        )
        result.agent_results["manager_summarize"] = final_result
        result.final_answer = final_result.get("reply", "")

        result.metadata["subtask_count"] = len(subtasks)
        result.metadata["worker_count"] = len(self.workers)
        result.metadata["subtasks"] = subtasks
        return result


# ============================================================================
# 编排器工厂
# ============================================================================

def create_orchestrator(
    mode: str,
    agents: List[RoleAgent],
    **kwargs,
) -> Any:
    """创建编排器（工厂函数）。

    Args:
        mode: 编排模式（sequential/parallel/debate/vote/hierarchical）
        agents: agent 列表
        **kwargs: 额外参数

    Returns:
        编排器实例
    """
    mode = mode.lower()
    if mode == "sequential":
        return SequentialOrchestrator(agents, **kwargs)
    elif mode == "parallel":
        return ParallelOrchestrator(agents, **kwargs)
    elif mode == "debate":
        if len(agents) < 2:
            raise ValueError("debate mode requires at least 2 agents (pro, con)")
        judge = kwargs.pop("judge", None)
        return DebateOrchestrator(agents[0], agents[1], judge_agent=judge, **kwargs)
    elif mode == "vote":
        return VoteOrchestrator(agents, **kwargs)
    elif mode == "hierarchical":
        if len(agents) < 2:
            raise ValueError("hierarchical mode requires at least 2 agents (manager, workers)")
        return HierarchicalOrchestrator(agents[0], agents[1:], **kwargs)
    else:
        raise ValueError(f"unknown orchestration mode: {mode}")
