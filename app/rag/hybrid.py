"""app/rag/hybrid.py — 混合检索。

结合向量检索和关键词检索（BM25），提高检索质量。
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from app.rag.vector_store import VectorRecord, BaseVectorStore
from app.retrieval import tokenize, relevance


@dataclass
class HybridResult:
    """混合检索结果。"""
    records: List[VectorRecord]  # 合并后的记录
    vector_scores: Dict[str, float]  # 向量检索分数
    keyword_scores: Dict[str, float]  # 关键词检索分数


class BM25Retriever:
    """BM25 关键词检索。

    纯 Python 实现，无外部依赖。
    """

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        """初始化 BM25 检索器。

        Args:
            k1: BM25 k1 参数
            b: BM25 b 参数
        """
        self.k1 = k1
        self.b = b
        self._documents: List[str] = []
        self._doc_tokens: List[list] = []
        self._avg_doc_len: float = 0.0
        self._df: Counter = Counter()  # 文档频率

    def add_documents(self, documents: List[str]) -> None:
        """添加文档。"""
        for doc in documents:
            tokens = list(tokenize(doc))  # 转为 list 以支持 count
            self._documents.append(doc)
            self._doc_tokens.append(tokens)
            self._df.update(tokens)

        # 计算平均文档长度
        if self._doc_tokens:
            self._avg_doc_len = sum(len(t) for t in self._doc_tokens) / len(self._doc_tokens)

    def search(self, query: str, top_k: int = 5) -> List[Tuple[int, float]]:
        """BM25 搜索。

        Returns:
            (文档索引, 分数) 列表
        """
        if not self._documents:
            return []

        query_tokens = tokenize(query)
        if not query_tokens:
            return []

        scores = []
        for i, doc_tokens in enumerate(self._doc_tokens):
            score = 0.0
            doc_len = len(doc_tokens)
            for token in query_tokens:
                if token not in doc_tokens:
                    continue
                # BM25 公式
                tf = doc_tokens.count(token)
                df = self._df.get(token, 0)
                idf = math.log((len(self._documents) - df + 0.5) / (df + 0.5) + 1)
                tf_norm = (tf * (self.k1 + 1)) / (
                    tf + self.k1 * (1 - self.b + self.b * doc_len / max(self._avg_doc_len, 1))
                )
                score += idf * tf_norm
            scores.append((i, score))

        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:top_k]


class HybridRetriever:
    """混合检索器。

    结合向量检索和 BM25 关键词检索，使用加权融合或 RRF（Reciprocal Rank Fusion）。
    """

    def __init__(
        self,
        vector_store: BaseVectorStore,
        embedder: Any = None,
        bm25_retriever: Optional[BM25Retriever] = None,
        fusion_method: str = "weighted",
        vector_weight: float = 0.6,
        keyword_weight: float = 0.4,
        rrf_k: int = 60,
    ):
        """初始化混合检索器。

        Args:
            vector_store: 向量存储
            embedder: 嵌入模型（需要有 embed 方法）
            bm25_retriever: BM25 检索器（可选，自动创建）
            fusion_method: 融合方法（weighted/rrf）
            vector_weight: 向量检索权重（weighted 方法）
            keyword_weight: 关键词检索权重（weighted 方法）
            rrf_k: RRF k 参数
        """
        self.vector_store = vector_store
        self.embedder = embedder
        self.bm25_retriever = bm25_retriever or BM25Retriever()
        self.fusion_method = fusion_method
        self.vector_weight = vector_weight
        self.keyword_weight = keyword_weight
        self.rrf_k = rrf_k
        self._documents: List[str] = []
        self._doc_ids: List[str] = []

    def add_documents(
        self,
        documents: List[str],
        ids: Optional[List[str]] = None,
        metadata: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """添加文档到混合检索器。

        Args:
            documents: 文档文本列表
            ids: 文档 ID 列表（可选）
            metadata: 元数据列表（可选）
        """
        if ids is None:
            ids = [f"doc_{i}" for i in range(len(documents))]
        if metadata is None:
            metadata = [{} for _ in range(len(documents))]

        # 添加到 BM25
        self.bm25_retriever.add_documents(documents)

        # 添加到向量存储
        if self.embedder is not None:
            vectors = self.embedder.embed(documents)
        else:
            # 没有嵌入模型，使用零向量
            vectors = [[0.0] * 384 for _ in documents]

        records = [
            VectorRecord(
                id=id,
                text=doc,
                vector=vec,
                metadata=meta,
            )
            for id, doc, vec, meta in zip(ids, documents, vectors, metadata)
        ]
        self.vector_store.add(records)

        # 保存文档映射
        self._documents.extend(documents)
        self._doc_ids.extend(ids)

    def search(
        self,
        query: str,
        top_k: int = 5,
        filter: Optional[Dict[str, Any]] = None,
    ) -> HybridResult:
        """混合检索。

        Args:
            query: 查询文本
            top_k: 返回结果数
            filter: 过滤条件

        Returns:
            混合检索结果
        """
        # 1. 向量检索
        vector_results = []
        if self.embedder is not None:
            query_vector = self.embedder.embed([query])[0]
            vector_results = self.vector_store.search(
                query_vector, top_k=top_k * 2, filter=filter
            )

        # 2. BM25 检索
        bm25_results = self.bm25_retriever.search(query, top_k=top_k * 2)

        # 3. 融合结果
        vector_scores = {r.id: r.score for r in vector_results}
        keyword_scores = {}
        for doc_idx, score in bm25_results:
            if doc_idx < len(self._doc_ids):
                doc_id = self._doc_ids[doc_idx]
                keyword_scores[doc_id] = score

        # 合并所有 ID
        all_ids = set(vector_scores.keys()) | set(keyword_scores.keys())

        # 计算融合分数
        fused_scores = {}
        if self.fusion_method == "weighted":
            for id in all_ids:
                v_score = vector_scores.get(id, 0.0)
                k_score = keyword_scores.get(id, 0.0)
                # 归一化关键词分数
                max_k = max(keyword_scores.values()) if keyword_scores else 1.0
                k_norm = k_score / max_k if max_k > 0 else 0.0
                fused_scores[id] = self.vector_weight * v_score + self.keyword_weight * k_norm
        elif self.fusion_method == "rrf":
            # RRF (Reciprocal Rank Fusion)
            vector_ranks = {r.id: i + 1 for i, r in enumerate(vector_results)}
            keyword_ranks = {}
            for i, (doc_idx, _) in enumerate(bm25_results):
                if doc_idx < len(self._doc_ids):
                    keyword_ranks[self._doc_ids[doc_idx]] = i + 1

            for id in all_ids:
                v_rank = vector_ranks.get(id, len(vector_results) + 1)
                k_rank = keyword_ranks.get(id, len(bm25_results) + 1)
                fused_scores[id] = 1.0 / (self.rrf_k + v_rank) + 1.0 / (self.rrf_k + k_rank)

        # 按融合分数排序
        sorted_ids = sorted(fused_scores.keys(), key=lambda x: fused_scores[x], reverse=True)

        # 构建结果记录
        records = []
        vector_record_map = {r.id: r for r in vector_results}
        for id in sorted_ids[:top_k]:
            if id in vector_record_map:
                record = vector_record_map[id]
                record.score = fused_scores[id]
            else:
                # 从文档映射中查找
                if id in self._doc_ids:
                    idx = self._doc_ids.index(id)
                    record = VectorRecord(
                        id=id,
                        text=self._documents[idx],
                        vector=[],
                        score=fused_scores[id],
                    )
                else:
                    continue
            records.append(record)

        return HybridResult(
            records=records,
            vector_scores=vector_scores,
            keyword_scores=keyword_scores,
        )
