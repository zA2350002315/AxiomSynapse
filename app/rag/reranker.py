"""app/rag/reranker.py — 检索结果重排序。

支持多种重排序策略：交叉编码器、LLM 重排、简单规则重排。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from app.rag.vector_store import VectorRecord


class BaseReranker:
    """重排序器基类。"""

    def rerank(
        self,
        query: str,
        records: List[VectorRecord],
        top_k: Optional[int] = None,
    ) -> List[VectorRecord]:
        """重排序检索结果。"""
        raise NotImplementedError


class SimpleReranker(BaseReranker):
    """简单规则重排序。

    基于关键词覆盖率和位置的简单重排序，无外部依赖。
    """

    def __init__(self, weight_keyword: float = 0.6, weight_vector: float = 0.4):
        """初始化简单重排序器。

        Args:
            weight_keyword: 关键词分数权重
            weight_vector: 向量分数权重
        """
        self.weight_keyword = weight_keyword
        self.weight_vector = weight_vector

    def rerank(
        self,
        query: str,
        records: List[VectorRecord],
        top_k: Optional[int] = None,
    ) -> List[VectorRecord]:
        """简单规则重排序。"""
        if not records:
            return []

        # 计算关键词覆盖率
        query_tokens = set(query.lower().split())
        for record in records:
            text_tokens = set(record.text.lower().split())
            if query_tokens:
                keyword_score = len(query_tokens & text_tokens) / len(query_tokens)
            else:
                keyword_score = 0.0
            # 综合分数
            record.score = (
                self.weight_keyword * keyword_score +
                self.weight_vector * record.score
            )

        # 排序
        records.sort(key=lambda r: r.score, reverse=True)
        return records[:top_k] if top_k else records


class CrossEncoderReranker(BaseReranker):
    """交叉编码器重排序。

    使用 sentence-transformers 的 CrossEncoder 模型进行重排序。
    依赖 sentence-transformers 库。
    """

    def __init__(self, model_name: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"):
        """初始化交叉编码器重排序器。

        Args:
            model_name: CrossEncoder 模型名称
        """
        self.model_name = model_name
        self._model = None

    def _get_model(self):
        """获取模型。"""
        if self._model is None:
            from sentence_transformers import CrossEncoder
            self._model = CrossEncoder(self.model_name)
        return self._model

    def rerank(
        self,
        query: str,
        records: List[VectorRecord],
        top_k: Optional[int] = None,
    ) -> List[VectorRecord]:
        """交叉编码器重排序。"""
        if not records:
            return []

        model = self._get_model()
        pairs = [(query, record.text) for record in records]
        scores = model.predict(pairs)

        for record, score in zip(records, scores):
            record.score = float(score)

        records.sort(key=lambda r: r.score, reverse=True)
        return records[:top_k] if top_k else records


class LLMReranker(BaseReranker):
    """LLM 重排序。

    使用 LLM 对检索结果进行相关性评分和重排序。
    """

    def __init__(
        self,
        llm_client: Any = None,
        model: Optional[str] = None,
        prompt_template: Optional[str] = None,
    ):
        """初始化 LLM 重排序器。

        Args:
            llm_client: LLM 客户端（需要有 chat 方法）
            model: 使用的模型
            prompt_template: 提示词模板
        """
        self.llm_client = llm_client
        self.model = model
        self.prompt_template = prompt_template or self._default_prompt

    @staticmethod
    def _default_prompt(query: str, documents: List[str]) -> str:
        """默认提示词模板。"""
        docs_text = "\n\n".join(
            f"文档 {i+1}:\n{doc}" for i, doc in enumerate(documents)
        )
        return f"""请评估以下文档与查询的相关性，为每个文档给出 0-10 的分数。

查询：{query}

{docs_text}

请按以下格式输出：
文档 1: 分数
文档 2: 分数
...
"""

    def rerank(
        self,
        query: str,
        records: List[VectorRecord],
        top_k: Optional[int] = None,
    ) -> List[VectorRecord]:
        """LLM 重排序。"""
        if not records:
            return []

        if self.llm_client is None:
            # 没有 LLM 客户端，退化为简单重排序
            return SimpleReranker().rerank(query, records, top_k)

        # 构建提示词
        documents = [record.text for record in records]
        prompt = self.prompt_template(query, documents)

        # 调用 LLM
        try:
            response = self.llm_client.chat(
                messages=[{"role": "user", "content": prompt}],
                model=self.model,
            )
            scores_text = response if isinstance(response, str) else response.get("content", "")
        except Exception:
            # LLM 调用失败，退化为简单重排序
            return SimpleReranker().rerank(query, records, top_k)

        # 解析分数
        scores = self._parse_scores(scores_text, len(records))
        for record, score in zip(records, scores):
            record.score = score

        records.sort(key=lambda r: r.score, reverse=True)
        return records[:top_k] if top_k else records

    @staticmethod
    def _parse_scores(text: str, num_docs: int) -> List[float]:
        """解析 LLM 输出的分数。"""
        import re
        scores = []
        # 匹配 "文档 N: 分数" 格式
        matches = re.findall(r'文档\s*(\d+)\s*[:：]\s*(\d+(?:\.\d+)?)', text)
        if matches:
            score_dict = {int(i): float(s) for i, s in matches}
            scores = [score_dict.get(i + 1, 0.0) for i in range(num_docs)]
        else:
            # 尝试匹配数字列表
            numbers = re.findall(r'\d+(?:\.\d+)?', text)
            if numbers:
                scores = [float(n) for n in numbers[:num_docs]]
            else:
                scores = [0.0] * num_docs
        return scores


# ============================================================================
# 重排序器工厂
# ============================================================================

def create_reranker(
    strategy: str = "simple",
    **kwargs,
) -> BaseReranker:
    """创建重排序器（工厂函数）。

    Args:
        strategy: 重排序策略（simple/cross_encoder/llm）
        **kwargs: 额外参数

    Returns:
        重排序器实例
    """
    strategy = strategy.lower()
    if strategy == "simple":
        return SimpleReranker(**kwargs)
    elif strategy == "cross_encoder":
        return CrossEncoderReranker(**kwargs)
    elif strategy == "llm":
        return LLMReranker(**kwargs)
    else:
        raise ValueError(f"unknown reranker strategy: {strategy}")
