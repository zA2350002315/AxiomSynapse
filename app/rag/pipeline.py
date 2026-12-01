"""app/rag/pipeline.py — RAG 检索流水线。

完整的 RAG 流水线：query 改写 → 检索 → 重排 → 上下文组装。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import wraps
import threading
from typing import Any, Callable, Dict, List, Optional

from app.rag.chunker import BaseChunker, create_chunker
from app.rag.vector_store import BaseVectorStore, VectorRecord, create_vector_store
from app.rag.reranker import BaseReranker, create_reranker
from app.rag.hybrid import HybridRetriever


def _serialized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapped


@dataclass
class RAGResult:
    """RAG 检索结果。"""
    query: str  # 原始查询
    rewritten_query: str  # 改写后的查询
    contexts: List[str]  # 检索到的上下文文本
    records: List[VectorRecord]  # 检索到的记录
    metadata: Dict[str, Any] = field(default_factory=dict)  # 元数据

    def to_dict(self) -> Dict[str, Any]:
        return {
            "query": self.query,
            "rewritten_query": self.rewritten_query,
            "contexts": self.contexts,
            "metadata": self.metadata,
        }


class QueryRewriter:
    """查询改写器。

    支持多种改写策略：原样、扩展、LLM 改写。
    """

    def __init__(
        self,
        strategy: str = "identity",
        llm_client: Any = None,
        model: Optional[str] = None,
    ):
        """初始化查询改写器。

        Args:
            strategy: 改写策略（identity/expand/llm）
            llm_client: LLM 客户端
            model: 使用的模型
        """
        self.strategy = strategy
        self.llm_client = llm_client
        self.model = model

    def rewrite(self, query: str) -> str:
        """改写查询。"""
        if self.strategy == "identity":
            return query
        elif self.strategy == "expand":
            return self._expand_query(query)
        elif self.strategy == "llm":
            return self._llm_rewrite(query)
        else:
            return query

    @staticmethod
    def _expand_query(query: str) -> str:
        """简单扩展查询（添加同义词）。"""
        # 简单的同义词扩展（实际使用中可以更复杂）
        synonyms = {
            "如何": "怎么 怎样 方法",
            "什么": "哪些 啥",
            "为什么": "原因 为啥",
            "好吗": "怎么样 如何",
        }
        expanded = query
        for word, syn in synonyms.items():
            if word in expanded:
                expanded = expanded.replace(word, f"{word} {syn}")
        return expanded

    def _llm_rewrite(self, query: str) -> str:
        """LLM 改写查询。"""
        if self.llm_client is None:
            return query

        prompt = f"""请将以下用户查询改写为更适合检索的关键词查询，保持原意但更简洁：

原始查询：{query}

改写后的查询："""

        try:
            response = self.llm_client.chat(
                messages=[{"role": "user", "content": prompt}],
                model=self.model,
            )
            rewritten = response if isinstance(response, str) else response.get("content", query)
            return rewritten.strip() or query
        except Exception:
            return query


class ContextAssembler:
    """上下文组装器。

    将检索到的文档块组装为 LLM 可用的上下文。
    """

    def __init__(
        self,
        max_context_length: int = 4000,
        template: Optional[str] = None,
        include_metadata: bool = True,
    ):
        """初始化上下文组装器。

        Args:
            max_context_length: 最大上下文长度（字符数）
            template: 上下文模板（可选）
            include_metadata: 是否包含元数据
        """
        self.max_context_length = max_context_length
        self.template = template or self._default_template
        self.include_metadata = include_metadata

    @staticmethod
    def _default_template(records: List[VectorRecord]) -> str:
        """默认上下文模板。"""
        parts = []
        for i, record in enumerate(records):
            part = f"[文档 {i+1}]\n{record.text}"
            if record.metadata:
                meta_str = ", ".join(f"{k}={v}" for k, v in record.metadata.items() if v)
                if meta_str:
                    part += f"\n（元数据：{meta_str}）"
            parts.append(part)
        return "\n\n".join(parts)

    def assemble(self, records: List[VectorRecord]) -> str:
        """组装上下文。"""
        if not records:
            return ""

        # 按最大长度截断
        context = self.template(records)
        if len(context) > self.max_context_length:
            context = context[:self.max_context_length] + "..."

        return context


class RAGPipeline:
    """RAG 检索流水线。

    完整流程：query 改写 → 检索 → 重排 → 上下文组装。
    """

    def __init__(
        self,
        vector_store: Optional[BaseVectorStore] = None,
        chunker: Optional[BaseChunker] = None,
        reranker: Optional[BaseReranker] = None,
        query_rewriter: Optional[QueryRewriter] = None,
        context_assembler: Optional[ContextAssembler] = None,
        embedder: Any = None,
        hybrid_retriever: Optional[HybridRetriever] = None,
        top_k: int = 5,
        use_hybrid: bool = False,
    ):
        """初始化 RAG 流水线。

        Args:
            vector_store: 向量存储
            chunker: 分块器
            reranker: 重排序器
            query_rewriter: 查询改写器
            context_assembler: 上下文组装器
            embedder: 嵌入模型
            hybrid_retriever: 混合检索器
            top_k: 返回结果数
            use_hybrid: 是否使用混合检索
        """
        self.vector_store = vector_store or create_vector_store("memory")
        self.chunker = chunker or create_chunker("recursive")
        self.reranker = reranker or create_reranker("simple")
        self.query_rewriter = query_rewriter or QueryRewriter("identity")
        self.context_assembler = context_assembler or ContextAssembler()
        self.embedder = embedder
        self.hybrid_retriever = hybrid_retriever
        self.top_k = top_k
        self.use_hybrid = use_hybrid
        self._lock = threading.RLock()

        # 如果使用混合检索且没有提供，自动创建
        if self.use_hybrid and self.hybrid_retriever is None:
            self.hybrid_retriever = HybridRetriever(
                vector_store=self.vector_store,
                embedder=self.embedder,
            )

    @_serialized
    def add_documents(
        self,
        documents: List[str],
        ids: Optional[List[str]] = None,
        metadata: Optional[List[Dict[str, Any]]] = None,
        chunk: bool = True,
    ) -> int:
        """添加文档到 RAG 流水线。

        Args:
            documents: 文档文本列表
            ids: 文档 ID 列表
            metadata: 元数据列表
            chunk: 是否分块

        Returns:
            添加的块数
        """
        if ids is None:
            ids = [f"doc_{i}" for i in range(len(documents))]
        if metadata is None:
            metadata = [{} for _ in range(len(documents))]

        all_chunks = []
        all_chunk_ids = []
        all_chunk_metadata = []

        for doc, doc_id, doc_meta in zip(documents, ids, metadata):
            if chunk:
                chunks = self.chunker.chunk(doc)
                for i, chunk in enumerate(chunks):
                    all_chunks.append(chunk.text)
                    all_chunk_ids.append(f"{doc_id}_chunk_{i}")
                    chunk_meta = dict(doc_meta)
                    chunk_meta.update(chunk.metadata)
                    chunk_meta["doc_id"] = doc_id
                    chunk_meta["chunk_index"] = i
                    all_chunk_metadata.append(chunk_meta)
            else:
                all_chunks.append(doc)
                all_chunk_ids.append(doc_id)
                all_chunk_metadata.append(doc_meta)

        # 添加到向量存储
        if self.embedder is not None:
            vectors = self.embedder.embed(all_chunks)
        else:
            # 没有嵌入模型，使用零向量
            vectors = [[0.0] * 384 for _ in all_chunks]

        records = [
            VectorRecord(
                id=id,
                text=text,
                vector=vec,
                metadata=meta,
            )
            for id, text, vec, meta in zip(all_chunk_ids, all_chunks, vectors, all_chunk_metadata)
        ]
        self.vector_store.add(records)

        # 如果使用混合检索，也添加到 BM25
        if self.hybrid_retriever is not None:
            self.hybrid_retriever.add_documents(
                all_chunks,
                ids=all_chunk_ids,
                metadata=all_chunk_metadata,
            )

        return len(all_chunks)

    @_serialized
    def count_chunks(self) -> int:
        count = getattr(self.vector_store, "count", None)
        return int(count()) if count else 0

    @_serialized
    def search_by_metadata(self, metadata: Dict[str, Any]) -> List[VectorRecord]:
        search = getattr(self.vector_store, "search_by_metadata", None)
        return list(search(metadata)) if search else []

    @_serialized
    def delete_by_metadata(self, metadata: Dict[str, Any]) -> None:
        delete = getattr(self.vector_store, "delete_by_metadata", None)
        if delete:
            delete(metadata)

    @_serialized
    def search(
        self,
        query: str,
        top_k: Optional[int] = None,
        filter: Optional[Dict[str, Any]] = None,
        rewrite: bool = True,
        rerank: bool = True,
    ) -> RAGResult:
        """执行 RAG 检索。

        Args:
            query: 查询文本
            top_k: 返回结果数
            filter: 过滤条件
            rewrite: 是否改写查询
            rerank: 是否重排序

        Returns:
            RAG 检索结果
        """
        top_k = top_k or self.top_k

        # 1. 查询改写
        rewritten_query = self.query_rewriter.rewrite(query) if rewrite else query

        # 2. 检索
        if self.use_hybrid and self.hybrid_retriever is not None:
            hybrid_result = self.hybrid_retriever.search(
                rewritten_query, top_k=top_k * 2, filter=filter
            )
            records = hybrid_result.records
        else:
            if self.embedder is not None:
                query_vector = self.embedder.embed([rewritten_query])[0]
            else:
                query_vector = [0.0] * 384
            records = self.vector_store.search(
                query_vector, top_k=top_k * 2, filter=filter
            )

        # 3. 重排序
        if rerank and records:
            records = self.reranker.rerank(rewritten_query, records, top_k=top_k)
        else:
            records = records[:top_k]

        # 4. 上下文组装
        contexts = [r.text for r in records]
        context_text = self.context_assembler.assemble(records)

        return RAGResult(
            query=query,
            rewritten_query=rewritten_query,
            contexts=contexts,
            records=records,
            metadata={
                "context_text": context_text,
                "num_results": len(records),
                "use_hybrid": self.use_hybrid,
                "rewrite": rewrite,
                "rerank": rerank,
            },
        )

    @_serialized
    def clear(self) -> None:
        """清空所有文档。"""
        self.vector_store.clear()
        if self.hybrid_retriever is not None:
            self.hybrid_retriever = HybridRetriever(
                vector_store=self.vector_store,
                embedder=self.embedder,
            )


# ============================================================================
# RAG 流水线工厂
# ============================================================================

def create_rag_pipeline(
    vector_store: str = "memory",
    chunker: str = "recursive",
    reranker: str = "simple",
    query_rewriter: str = "identity",
    top_k: int = 5,
    use_hybrid: bool = False,
    **kwargs,
) -> RAGPipeline:
    """创建 RAG 流水线（工厂函数）。

    Args:
        vector_store: 向量存储后端
        chunker: 分块策略
        reranker: 重排序策略
        query_rewriter: 查询改写策略
        top_k: 返回结果数
        use_hybrid: 是否使用混合检索
        **kwargs: 额外参数

    Returns:
        RAG 流水线实例
    """
    return RAGPipeline(
        vector_store=create_vector_store(vector_store, **kwargs),
        chunker=create_chunker(chunker, **kwargs),
        reranker=create_reranker(reranker, **kwargs),
        query_rewriter=QueryRewriter(query_rewriter),
        top_k=top_k,
        use_hybrid=use_hybrid,
    )
