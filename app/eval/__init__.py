"""app/eval — 评估框架。

提供离线评估能力，支撑 prompt / 模型 / 工具的迭代决策。
支持数据集管理、评估运行、指标计算、评分器、报告生成。

使用方式：
    from app.eval import EvalDataset, EvalRunner, create_scorer, run_evaluation

    # 创建数据集
    dataset = EvalDataset(name="test", version="1.0.0")
    dataset.add_sample(EvalSample(id="1", input="问题", expected_output="答案"))

    # 运行评估
    report = run_evaluation(agent_fn, dataset, scorer_type="rule")
    print(report.metrics)
"""
from app.eval.dataset import (
    EvalSample,
    DatasetInfo,
    EvalDataset,
    create_example_dataset,
)
from app.eval.metrics import (
    EvalMetrics,
    calculate_accuracy,
    calculate_tool_call_success_rate,
    calculate_avg_steps,
    calculate_avg_latency,
    calculate_avg_tokens,
    calculate_avg_cost,
    calculate_error_rate,
    calculate_all_metrics,
    levenshtein_distance,
    text_similarity,
    keyword_match_score,
)
from app.eval.scorer import (
    ScoreResult,
    BaseScorer,
    RuleScorer,
    LLMScorer,
    HumanScorer,
    create_scorer,
)
from app.eval.runner import (
    EvalResult,
    EvalReport,
    EvalRunner,
    run_evaluation,
    compare_reports,
)

__all__ = [
    # 数据集
    "EvalSample",
    "DatasetInfo",
    "EvalDataset",
    "create_example_dataset",
    # 指标
    "EvalMetrics",
    "calculate_accuracy",
    "calculate_tool_call_success_rate",
    "calculate_avg_steps",
    "calculate_avg_latency",
    "calculate_avg_tokens",
    "calculate_avg_cost",
    "calculate_error_rate",
    "calculate_all_metrics",
    "levenshtein_distance",
    "text_similarity",
    "keyword_match_score",
    # 评分器
    "ScoreResult",
    "BaseScorer",
    "RuleScorer",
    "LLMScorer",
    "HumanScorer",
    "create_scorer",
    # 运行器
    "EvalResult",
    "EvalReport",
    "EvalRunner",
    "run_evaluation",
    "compare_reports",
]
