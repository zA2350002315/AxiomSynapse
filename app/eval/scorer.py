"""app/eval/scorer.py — 评估评分器。

支持规则评分、LLM 评分、人工评分三种方式。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from app.eval.metrics import text_similarity, keyword_match_score


@dataclass
class ScoreResult:
    """评分结果。"""
    sample_id: str
    score: float  # 总分（0-1）
    scores: Dict[str, float] = field(default_factory=dict)  # 各维度分数
    feedback: str = ""  # 评分反馈
    scorer: str = ""  # 评分器名称

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sample_id": self.sample_id,
            "score": self.score,
            "scores": self.scores,
            "feedback": self.feedback,
            "scorer": self.scorer,
        }


class BaseScorer:
    """评分器基类。"""

    def __init__(self, name: str = "base"):
        self.name = name

    def score(
        self,
        sample_id: str,
        input_text: str,
        output: str,
        expected_output: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ScoreResult:
        """评分。

        Args:
            sample_id: 样本 ID
            input_text: 输入
            output: 实际输出
            expected_output: 期望输出
            metadata: 元数据

        Returns:
            评分结果
        """
        raise NotImplementedError


class RuleScorer(BaseScorer):
    """规则评分器。

    基于文本相似度和关键词匹配的规则评分。
    """

    def __init__(
        self,
        similarity_weight: float = 0.5,
        keyword_weight: float = 0.5,
    ):
        """初始化规则评分器。

        Args:
            similarity_weight: 文本相似度权重
            keyword_weight: 关键词匹配权重
        """
        super().__init__(name="rule")
        self.similarity_weight = similarity_weight
        self.keyword_weight = keyword_weight

    def score(
        self,
        sample_id: str,
        input_text: str,
        output: str,
        expected_output: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ScoreResult:
        """规则评分。"""
        if not expected_output:
            # 无期望输出，检查是否有错误
            has_error = "error" in output.lower() or "失败" in output
            score = 0.0 if has_error else 1.0
            return ScoreResult(
                sample_id=sample_id,
                score=score,
                scores={"no_error": score},
                feedback="无期望输出，仅检查错误" if not has_error else "输出包含错误",
                scorer=self.name,
            )

        # 计算相似度
        sim_score = text_similarity(output, expected_output)
        kw_score = keyword_match_score(output, expected_output)

        # 加权总分
        total_score = self.similarity_weight * sim_score + self.keyword_weight * kw_score

        return ScoreResult(
            sample_id=sample_id,
            score=total_score,
            scores={
                "similarity": sim_score,
                "keyword_match": kw_score,
            },
            feedback=f"相似度: {sim_score:.2f}, 关键词匹配: {kw_score:.2f}",
            scorer=self.name,
        )


class LLMScorer(BaseScorer):
    """LLM 评分器。

    使用 LLM 对输出进行评分，支持自定义评分标准。
    """

    def __init__(
        self,
        llm_client: Any,
        model: Optional[str] = None,
        criteria: Optional[str] = None,
        score_range: tuple = (0, 10),
    ):
        """初始化 LLM 评分器。

        Args:
            llm_client: LLM 客户端（需要有 chat 方法）
            model: 使用的模型
            criteria: 评分标准（None=使用默认标准）
            score_range: 分数范围
        """
        super().__init__(name="llm")
        self.llm_client = llm_client
        self.model = model
        self.criteria = criteria or self._default_criteria()
        self.score_range = score_range

    @staticmethod
    def _default_criteria() -> str:
        """默认评分标准。"""
        return """请从以下维度评估回答质量（1-10分）：
1. 准确性：回答是否正确、符合事实
2. 完整性：回答是否完整、覆盖所有要点
3. 相关性：回答是否与问题相关
4. 清晰度：回答是否清晰、易于理解
5. 有用性：回答是否对用户有帮助

请输出 JSON 格式：
{"scores": {"accuracy": 0, "completeness": 0, "relevance": 0, "clarity": 0, "helpfulness": 0}, "total": 0, "feedback": "简短反馈"}"""

    def score(
        self,
        sample_id: str,
        input_text: str,
        output: str,
        expected_output: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ScoreResult:
        """LLM 评分。"""
        # 构建提示词
        prompt = f"""问题：{input_text}

回答：{output}

{"期望回答：" + expected_output if expected_output else ""}

{self.criteria}"""

        try:
            response = self.llm_client.chat(
                messages=[{"role": "user", "content": prompt}],
                model=self.model,
            )
            response_text = response if isinstance(response, str) else response.get("content", "")

            # 解析 JSON 评分
            import json
            import re
            json_match = re.search(r'\{[^{}]*\}', response_text, re.DOTALL)
            if json_match:
                score_data = json.loads(json_match.group())
                total = score_data.get("total", 0)
                # 归一化到 0-1
                normalized_score = total / self.score_range[1] if self.score_range[1] > 0 else 0
                return ScoreResult(
                    sample_id=sample_id,
                    score=normalized_score,
                    scores={k: v / self.score_range[1] for k, v in score_data.get("scores", {}).items()},
                    feedback=score_data.get("feedback", ""),
                    scorer=self.name,
                )
        except Exception as exc:
            pass

        # 解析失败，返回 0 分
        return ScoreResult(
            sample_id=sample_id,
            score=0.0,
            scores={},
            feedback="LLM 评分解析失败",
            scorer=self.name,
        )


class HumanScorer(BaseScorer):
    """人工评分器。

    支持人工评分的录入和管理。
    """

    def __init__(self):
        super().__init__(name="human")
        self._scores: Dict[str, ScoreResult] = {}

    def add_score(
        self,
        sample_id: str,
        score: float,
        feedback: str = "",
        scores: Optional[Dict[str, float]] = None,
    ) -> None:
        """添加人工评分。

        Args:
            sample_id: 样本 ID
            score: 总分（0-1）
            feedback: 反馈
            scores: 各维度分数
        """
        self._scores[sample_id] = ScoreResult(
            sample_id=sample_id,
            score=score,
            scores=scores or {},
            feedback=feedback,
            scorer=self.name,
        )

    def score(
        self,
        sample_id: str,
        input_text: str,
        output: str,
        expected_output: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ScoreResult:
        """获取人工评分。"""
        if sample_id in self._scores:
            return self._scores[sample_id]
        return ScoreResult(
            sample_id=sample_id,
            score=0.0,
            scores={},
            feedback="未评分",
            scorer=self.name,
        )


# ============================================================================
# 评分器工厂
# ============================================================================

def create_scorer(scorer_type: str = "rule", **kwargs) -> BaseScorer:
    """创建评分器（工厂函数）。

    Args:
        scorer_type: 评分器类型（rule/llm/human）
        **kwargs: 额外参数

    Returns:
        评分器实例
    """
    scorer_type = scorer_type.lower()
    if scorer_type == "rule":
        return RuleScorer(**kwargs)
    elif scorer_type == "llm":
        return LLMScorer(**kwargs)
    elif scorer_type == "human":
        return HumanScorer()
    else:
        raise ValueError(f"unknown scorer type: {scorer_type}")
