"""app/eval/metrics.py — 评估指标。

支持准确率、工具调用成功率、步数、成本、延迟等指标。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class EvalMetrics:
    """评估指标汇总。"""
    total_samples: int = 0
    accuracy: float = 0.0  # 准确率（0-1）
    tool_call_success_rate: float = 0.0  # 工具调用成功率
    avg_steps: float = 0.0  # 平均步数
    avg_latency: float = 0.0  # 平均延迟（秒）
    avg_tokens: float = 0.0  # 平均 token 数
    avg_cost: float = 0.0  # 平均成本（USD）
    error_rate: float = 0.0  # 错误率
    details: Dict[str, Any] = field(default_factory=dict)  # 详细指标

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_samples": self.total_samples,
            "accuracy": self.accuracy,
            "tool_call_success_rate": self.tool_call_success_rate,
            "avg_steps": self.avg_steps,
            "avg_latency": self.avg_latency,
            "avg_tokens": self.avg_tokens,
            "avg_cost": self.avg_cost,
            "error_rate": self.error_rate,
            "details": self.details,
        }


# ============================================================================
# 指标计算函数
# ============================================================================

def calculate_accuracy(results: List[Dict[str, Any]]) -> float:
    """计算准确率。

    对于有期望输出的样本，使用 LLM 评分或规则匹配；
    对于无期望输出的样本，无错误即视为正确。

    Args:
        results: 评估结果列表（每个包含 sample_id, output, error 等）

    Returns:
        准确率（0-1）
    """
    if not results:
        return 0.0

    correct = 0
    total = len(results)

    for result in results:
        if result.get("error"):
            continue  # 有错误的样本视为不正确
        score = result.get("score")
        if score is not None:
            value = score.get("score", 0) if isinstance(score, dict) else score.score
            correct += float(value >= 0.5)
        elif result.get("expected_output") is None:
            correct += 1

    return correct / total if total > 0 else 0.0


def calculate_tool_call_success_rate(results: List[Dict[str, Any]]) -> float:
    """计算工具调用成功率。

    Args:
        results: 评估结果列表

    Returns:
        工具调用成功率（0-1）
    """
    total_tool_calls = 0
    successful_tool_calls = 0

    for result in results:
        tools_used = result.get("tools_used", [])
        for tool in tools_used:
            total_tool_calls += 1
            if not tool.get("error"):
                successful_tool_calls += 1

    return successful_tool_calls / total_tool_calls if total_tool_calls > 0 else 1.0


def calculate_avg_steps(results: List[Dict[str, Any]]) -> float:
    """计算平均步数。

    Args:
        results: 评估结果列表

    Returns:
        平均步数
    """
    if not results:
        return 0.0
    total_steps = sum(result.get("steps", 0) for result in results)
    return total_steps / len(results)


def calculate_avg_latency(results: List[Dict[str, Any]]) -> float:
    """计算平均延迟。

    Args:
        results: 评估结果列表

    Returns:
        平均延迟（秒）
    """
    if not results:
        return 0.0
    total_latency = sum(result.get("latency", 0.0) for result in results)
    return total_latency / len(results)


def calculate_avg_tokens(results: List[Dict[str, Any]]) -> float:
    """计算平均 token 数。

    Args:
        results: 评估结果列表

    Returns:
        平均 token 数
    """
    if not results:
        return 0.0
    total_tokens = sum(result.get("tokens", 0) for result in results)
    return total_tokens / len(results)


def calculate_avg_cost(results: List[Dict[str, Any]]) -> float:
    """计算平均成本。

    Args:
        results: 评估结果列表

    Returns:
        平均成本（USD）
    """
    if not results:
        return 0.0
    total_cost = sum(result.get("cost", 0.0) for result in results)
    return total_cost / len(results)


def calculate_error_rate(results: List[Dict[str, Any]]) -> float:
    """计算错误率。

    Args:
        results: 评估结果列表

    Returns:
        错误率（0-1）
    """
    if not results:
        return 0.0
    errors = sum(1 for result in results if result.get("error"))
    return errors / len(results)


def calculate_all_metrics(results: List[Dict[str, Any]]) -> EvalMetrics:
    """计算所有评估指标。

    Args:
        results: 评估结果列表

    Returns:
        评估指标汇总
    """
    return EvalMetrics(
        total_samples=len(results),
        accuracy=calculate_accuracy(results),
        tool_call_success_rate=calculate_tool_call_success_rate(results),
        avg_steps=calculate_avg_steps(results),
        avg_latency=calculate_avg_latency(results),
        avg_tokens=calculate_avg_tokens(results),
        avg_cost=calculate_avg_cost(results),
        error_rate=calculate_error_rate(results),
    )


# ============================================================================
# 文本相似度指标
# ============================================================================

def levenshtein_distance(s1: str, s2: str) -> int:
    """计算编辑距离（Levenshtein distance）。

    Args:
        s1: 字符串1
        s2: 字符串2

    Returns:
        编辑距离
    """
    if len(s1) < len(s2):
        return levenshtein_distance(s2, s1)

    if len(s2) == 0:
        return len(s1)

    previous_row = range(len(s2) + 1)
    for i, c1 in enumerate(s1):
        current_row = [i + 1]
        for j, c2 in enumerate(s2):
            insertions = previous_row[j + 1] + 1
            deletions = current_row[j] + 1
            substitutions = previous_row[j] + (c1 != c2)
            current_row.append(min(insertions, deletions, substitutions))
        previous_row = current_row

    return previous_row[-1]


def text_similarity(s1: str, s2: str) -> float:
    """计算文本相似度（基于编辑距离）。

    Args:
        s1: 字符串1
        s2: 字符串2

    Returns:
        相似度（0-1）
    """
    if not s1 and not s2:
        return 1.0
    if not s1 or not s2:
        return 0.0

    distance = levenshtein_distance(s1, s2)
    max_len = max(len(s1), len(s2))
    return 1.0 - distance / max_len


def keyword_match_score(output: str, expected: str) -> float:
    """计算关键词匹配分数。

    Args:
        output: 实际输出
        expected: 期望输出

    Returns:
        匹配分数（0-1）
    """
    if not expected:
        return 1.0
    if not output:
        return 0.0

    # 简单的关键词匹配
    expected_words = set(re.findall(r'\w+', expected.lower()))
    output_words = set(re.findall(r'\w+', output.lower()))

    if not expected_words:
        return 1.0

    matched = expected_words & output_words
    return len(matched) / len(expected_words)
