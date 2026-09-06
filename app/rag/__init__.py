"""app/rag — RAG 检索流水线。

完整的 RAG 流水线：query 改写 → 检索 → 重排 → 上下文组装。
支持多种分块策略、向量存储后端、重排序策略和混合检索。

使用方式：
    from app.rag import RAGPipeline, create_rag_pipeline

    # 创建 RAG 流水线
    rag = create_rag_pipeline(vector_store="memory", chunker="recursive", top_k=5)

    # 添加文档
    rag.add_documents(["文档1内容", "文档2内容"])

    # 检索
    result = rag.search("查询文本")
    print(result.contexts)
"""
from app.rag.chunker import (
    Chunk,
    BaseChunker,
    FixedLengthChunker,
    RecursiveChunker,
    MarkdownChunker,
    SemanticChunker,
    create_chunker,
)
from app.rag.vector_store import (
    VectorRecord,
    BaseVectorStore,
    MemoryVectorStore,
    ChromaVectorStore,
    QdrantVectorStore,
    create_vector_store,
)
from app.rag.reranker import (
    BaseReranker,
    SimpleReranker,
    CrossEncoderReranker,
    LLMReranker,
    create_reranker,
)
from app.rag.hybrid import (
    HybridResult,
    BM25Retriever,
    HybridRetriever,
)
from app.rag.pipeline import (
    RAGResult,
    QueryRewriter,
    ContextAssembler,
    RAGPipeline,
    create_rag_pipeline,
)

__all__ = [
    # 分块
    "Chunk",
    "BaseChunker",
    "FixedLengthChunker",
    "RecursiveChunker",
    "MarkdownChunker",
    "SemanticChunker",
    "create_chunker",
    # 向量存储
    "VectorRecord",
    "BaseVectorStore",
    "MemoryVectorStore",
    "ChromaVectorStore",
    "QdrantVectorStore",
    "create_vector_store",
    # 重排序
    "BaseReranker",
    "SimpleReranker",
    "CrossEncoderReranker",
    "LLMReranker",
    "create_reranker",
    # 混合检索
    "HybridResult",
    "BM25Retriever",
    "HybridRetriever",
    # 流水线
    "RAGResult",
    "QueryRewriter",
    "ContextAssembler",
    "RAGPipeline",
    "create_rag_pipeline",
]
