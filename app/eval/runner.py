"""app/eval/runner.py — 评估运行器。

批量运行评估任务，收集结果，生成报告。
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from app.eval.dataset import EvalDataset, EvalSample
from app.eval.metrics import EvalMetrics, calculate_all_metrics
from app.eval.scorer import BaseScorer, ScoreResult, create_scorer


@dataclass
class EvalResult:
    """单个样本的评估结果。"""
    sample_id: str
    input: str
    output: str
    expected_output: Optional[str]
    error: Optional[str]
    latency: float
    steps: int
    tokens: int
    cost: float
    tools_used: List[Dict[str, Any]]
    score: Optional[ScoreResult] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sample_id": self.sample_id,
            "input": self.input,
            "output": self.output,
            "expected_output": self.expected_output,
            "error": self.error,
            "latency": self.latency,
            "steps": self.steps,
            "tokens": self.tokens,
            "cost": self.cost,
            "tools_used": self.tools_used,
            "score": self.score.to_dict() if self.score else None,
            "metadata": self.metadata,
        }


@dataclass
class EvalReport:
    """评估报告。"""
    dataset_name: str
    dataset_version: str
    total_samples: int
    completed_samples: int
    failed_samples: int
    metrics: EvalMetrics
    results: List[EvalResult]
    config: Dict[str, Any] = field(default_factory=dict)
    started_at: float = 0.0
    finished_at: float = 0.0

    @property
    def duration(self) -> float:
        """评估耗时（秒）。"""
        return self.finished_at - self.started_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dataset_name": self.dataset_name,
            "dataset_version": self.dataset_version,
            "total_samples": self.total_samples,
            "completed_samples": self.completed_samples,
            "failed_samples": self.failed_samples,
            "duration": self.duration,
            "metrics": self.metrics.to_dict(),
            "results": [r.to_dict() for r in self.results],
            "config": self.config,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }

    def save(self, path: str) -> None:
        """保存报告到 JSON 文件。"""
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)


class EvalRunner:
    """评估运行器。

    批量运行评估任务，支持同步和异步模式。
    """

    def __init__(
        self,
        agent_fn: Callable[[str], Any],
        scorer: Optional[BaseScorer] = None,
        max_concurrent: int = 4,
        timeout: float = 120.0,
    ):
        """初始化评估运行器。

        Args:
            agent_fn: Agent 调用函数（输入：问题，输出：结果字典）
            scorer: 评分器（None=不评分）
            max_concurrent: 最大并发数
            timeout: 超时时间（秒）
        """
        self.agent_fn = agent_fn
        self.scorer = scorer
        self.max_concurrent = max_concurrent
        self.timeout = timeout

    async def _run_single(self, sample: EvalSample) -> EvalResult:
        """运行单个样本评估。"""
        start_time = time.time()
        try:
            # 调用 agent
            result = await asyncio.wait_for(
                self._call_agent(sample.input),
                timeout=self.timeout,
            )

            latency = time.time() - start_time
            output = result.get("reply", "")
            error = result.get("error")
            steps = result.get("steps", 0)
            tokens = result.get("tokens", 0)
            cost = result.get("cost", 0.0)
            tools_used = result.get("tools_used", [])

            # 评分
            score = None
            if self.scorer:
                score = self.scorer.score(
                    sample_id=sample.id,
                    input_text=sample.input,
                    output=output,
                    expected_output=sample.expected_output,
                    metadata=sample.metadata,
                )

            return EvalResult(
                sample_id=sample.id,
                input=sample.input,
                output=output,
                expected_output=sample.expected_output,
                error=error,
                latency=latency,
                steps=steps,
                tokens=tokens,
                cost=cost,
                tools_used=tools_used,
                score=score,
                metadata=sample.metadata,
            )

        except asyncio.TimeoutError:
            latency = time.time() - start_time
            return EvalResult(
                sample_id=sample.id,
                input=sample.input,
                output="",
                expected_output=sample.expected_output,
                error=f"Timeout after {self.timeout}s",
                latency=latency,
                steps=0,
                tokens=0,
                cost=0.0,
                tools_used=[],
            )
        except Exception as exc:
            latency = time.time() - start_time
            return EvalResult(
                sample_id=sample.id,
                input=sample.input,
                output="",
                expected_output=sample.expected_output,
                error=str(exc),
                latency=latency,
                steps=0,
                tokens=0,
                cost=0.0,
                tools_used=[],
            )

    async def _call_agent(self, input_text: str) -> Dict[str, Any]:
        """调用 agent（支持同步和异步函数）。"""
        result = self.agent_fn(input_text)
        if asyncio.iscoroutine(result):
            result = await result
        return result if isinstance(result, dict) else {"reply": str(result)}

    async def run(
        self,
        dataset: EvalDataset,
        category: Optional[str] = None,
        tags: Optional[List[str]] = None,
        limit: Optional[int] = None,
    ) -> EvalReport:
        """运行评估。

        Args:
            dataset: 评估数据集
            category: 按类别筛选
            tags: 按标签筛选
            limit: 样本数量限制

        Returns:
            评估报告
        """
        samples = dataset.list_samples(category=category, tags=tags, limit=limit)
        started_at = time.time()

        # 并发控制
        semaphore = asyncio.Semaphore(self.max_concurrent)

        async def _run_with_semaphore(sample):
            async with semaphore:
                return await self._run_single(sample)

        # 批量运行
        tasks = [_run_with_semaphore(sample) for sample in samples]
        results = await asyncio.gather(*tasks)

        finished_at = time.time()

        # 计算指标
        metrics = calculate_all_metrics([r.to_dict() for r in results])

        # 统计
        completed = sum(1 for r in results if not r.error)
        failed = len(results) - completed

        return EvalReport(
            dataset_name=dataset.name,
            dataset_version=dataset.version,
            total_samples=len(samples),
            completed_samples=completed,
            failed_samples=failed,
            metrics=metrics,
            results=results,
            config={
                "max_concurrent": self.max_concurrent,
                "timeout": self.timeout,
                "scorer": self.scorer.name if self.scorer else None,
            },
            started_at=started_at,
            finished_at=finished_at,
        )

    def run_sync(
        self,
        dataset: EvalDataset,
        **kwargs,
    ) -> EvalReport:
        """同步运行评估。"""
        return asyncio.run(self.run(dataset, **kwargs))


# ============================================================================
# 便捷函数
# ============================================================================

def run_evaluation(
    agent_fn: Callable[[str], Any],
    dataset: EvalDataset,
    scorer_type: str = "rule",
    max_concurrent: int = 4,
    **kwargs,
) -> EvalReport:
    """运行评估（便捷函数）。

    Args:
        agent_fn: Agent 调用函数
        dataset: 评估数据集
        scorer_type: 评分器类型
        max_concurrent: 最大并发数
        **kwargs: 额外参数

    Returns:
        评估报告
    """
    scorer = create_scorer(scorer_type)
    runner = EvalRunner(
        agent_fn=agent_fn,
        scorer=scorer,
        max_concurrent=max_concurrent,
    )
    return runner.run_sync(dataset, **kwargs)


def compare_reports(report1: EvalReport, report2: EvalReport) -> Dict[str, Any]:
    """比较两个评估报告。

    Args:
        report1: 报告1（基线）
        report2: 报告2（对比）

    Returns:
        比较结果
    """
    comparison = {
        "baseline": {
            "dataset": report1.dataset_name,
            "accuracy": report1.metrics.accuracy,
            "avg_latency": report1.metrics.avg_latency,
            "avg_cost": report1.metrics.avg_cost,
        },
        "comparison": {
            "dataset": report2.dataset_name,
            "accuracy": report2.metrics.accuracy,
            "avg_latency": report2.metrics.avg_latency,
            "avg_cost": report2.metrics.avg_cost,
        },
        "diff": {
            "accuracy": report2.metrics.accuracy - report1.metrics.accuracy,
            "avg_latency": report2.metrics.avg_latency - report1.metrics.avg_latency,
            "avg_cost": report2.metrics.avg_cost - report1.metrics.avg_cost,
        },
    }
    return comparison
