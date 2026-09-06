"""tests/test_rag.py — RAG 检索流水线单元测试。"""
import pytest
from app.rag import (
    Chunk, FixedLengthChunker, RecursiveChunker, MarkdownChunker,
    create_chunker,
    VectorRecord, MemoryVectorStore, create_vector_store,
    SimpleReranker, create_reranker,
    BM25Retriever, HybridRetriever,
    RAGPipeline, QueryRewriter, ContextAssembler, create_rag_pipeline,
)


# ============================================================================
# Chunker 测试
# ============================================================================

class TestChunker:
    """分块器测试。"""

    def test_fixed_length_chunker(self):
        """测试固定长度分块。"""
        chunker = FixedLengthChunker(chunk_size=10, overlap=2)
        text = "0123456789abcdefghij"
        chunks = chunker.chunk(text)
        assert len(chunks) > 1
        assert all(len(c.text) <= 10 for c in chunks)
        assert chunks[0].text == "0123456789"

    def test_recursive_chunker(self):
        """测试递归分块。"""
        chunker = RecursiveChunker(chunk_size=20)
        text = "第一段。\n\n第二段。\n\n第三段。"
        chunks = chunker.chunk(text)
        assert len(chunks) >= 1
        assert all(len(c.text) <= 20 for c in chunks)

    def test_markdown_chunker(self):
        """测试 Markdown 分块。"""
        chunker = MarkdownChunker(chunk_size=100)
        text = "# 标题1\n\n内容1\n\n## 标题2\n\n内容2"
        chunks = chunker.chunk(text)
        assert len(chunks) >= 2
        assert any("标题1" in c.metadata.get("title", "") for c in chunks)

    def test_create_chunker(self):
        """测试分块器工厂。"""
        assert isinstance(create_chunker("fixed"), FixedLengthChunker)
        assert isinstance(create_chunker("recursive"), RecursiveChunker)
        assert isinstance(create_chunker("markdown"), MarkdownChunker)
        with pytest.raises(ValueError):
            create_chunker("unknown")


# ============================================================================
# VectorStore 测试
# ============================================================================

class TestVectorStore:
    """向量存储测试。"""

    def test_memory_vector_store_add_and_search(self):
        """测试内存向量存储添加和搜索。"""
        store = MemoryVectorStore()
        records = [
            VectorRecord(id="1", text="test1", vector=[1.0, 0.0, 0.0]),
            VectorRecord(id="2", text="test2", vector=[0.0, 1.0, 0.0]),
            VectorRecord(id="3", text="test3", vector=[1.0, 1.0, 0.0]),
        ]
        store.add(records)
        assert store.count() == 3

        # 搜索
        results = store.search([1.0, 0.0, 0.0], top_k=2)
        assert len(results) == 2
        assert results[0].id == "1"  # 最相似

    def test_memory_vector_store_delete(self):
        """测试内存向量存储删除。"""
        store = MemoryVectorStore()
        store.add([VectorRecord(id="1", text="test", vector=[1.0])])
        assert store.count() == 1
        store.delete(["1"])
        assert store.count() == 0

    def test_memory_vector_store_filter(self):
        """测试内存向量存储过滤。"""
        store = MemoryVectorStore()
        store.add([
            VectorRecord(id="1", text="test1", vector=[1.0], metadata={"type": "a"}),
            VectorRecord(id="2", text="test2", vector=[1.0], metadata={"type": "b"}),
        ])
        results = store.search([1.0], top_k=10, filter={"type": "a"})
        assert len(results) == 1
        assert results[0].id == "1"

    def test_create_vector_store(self):
        """测试向量存储工厂。"""
        assert isinstance(create_vector_store("memory"), MemoryVectorStore)
        with pytest.raises(ValueError):
            create_vector_store("unknown")


# ============================================================================
# Reranker 测试
# ============================================================================

class TestReranker:
    """重排序器测试。"""

    def test_simple_reranker(self):
        """测试简单重排序。"""
        reranker = SimpleReranker()
        records = [
            VectorRecord(id="1", text="python programming", vector=[], score=0.5),
            VectorRecord(id="2", text="java programming", vector=[], score=0.8),
        ]
        results = reranker.rerank("python", records)
        assert len(results) == 2
        # "python programming" 应该排第一（关键词匹配）
        assert results[0].id == "1"

    def test_create_reranker(self):
        """测试重排序器工厂。"""
        assert isinstance(create_reranker("simple"), SimpleReranker)
        with pytest.raises(ValueError):
            create_reranker("unknown")


# ============================================================================
# BM25 测试
# ============================================================================

class TestBM25:
    """BM25 检索测试。"""

    def test_bm25_basic(self):
        """测试 BM25 基本功能。"""
        bm25 = BM25Retriever()
        bm25.add_documents([
            "python programming language",
            "java programming language",
            "python data science",
        ])
        results = bm25.search("python", top_k=2)
        assert len(results) == 2
        # 包含 "python" 的文档应该排前面
        assert results[0][0] in [0, 2]


# ============================================================================
# QueryRewriter 测试
# ============================================================================

class TestQueryRewriter:
    """查询改写器测试。"""

    def test_identity_rewriter(self):
        """测试原样改写。"""
        rewriter = QueryRewriter("identity")
        assert rewriter.rewrite("test query") == "test query"

    def test_expand_rewriter(self):
        """测试扩展改写。"""
        rewriter = QueryRewriter("expand")
        result = rewriter.rewrite("如何学习")
        assert "如何" in result
        assert len(result) > len("如何学习")


# ============================================================================
# ContextAssembler 测试
# ============================================================================

class TestContextAssembler:
    """上下文组装器测试。"""

    def test_assemble_basic(self):
        """测试基本组装。"""
        assembler = ContextAssembler(max_context_length=100)
        records = [
            VectorRecord(id="1", text="content1", vector=[]),
            VectorRecord(id="2", text="content2", vector=[]),
        ]
        context = assembler.assemble(records)
        assert "content1" in context
        assert "content2" in context

    def test_assemble_truncation(self):
        """测试组装截断。"""
        assembler = ContextAssembler(max_context_length=10)
        records = [VectorRecord(id="1", text="a" * 100, vector=[])]
        context = assembler.assemble(records)
        assert len(context) <= 15  # 10 + "..."


# ============================================================================
# RAGPipeline 测试
# ============================================================================

class TestRAGPipeline:
    """RAG 流水线测试。"""

    def test_create_pipeline(self):
        """测试创建流水线。"""
        rag = create_rag_pipeline(vector_store="memory", chunker="recursive", top_k=3)
        assert isinstance(rag, RAGPipeline)
        assert rag.top_k == 3

    def test_add_documents(self):
        """测试添加文档。"""
        rag = create_rag_pipeline(chunker="fixed", top_k=5)
        num = rag.add_documents(["test document 1", "test document 2"])
        assert num == 2

    def test_search(self):
        """测试检索。"""
        rag = create_rag_pipeline(chunker="fixed", top_k=2)
        rag.add_documents([
            "python programming tutorial",
            "java programming guide",
            "python data science",
        ])
        result = rag.search("python")
        assert len(result.records) <= 2
        assert result.query == "python"
        assert len(result.contexts) > 0

    def test_search_with_rewrite(self):
        """测试带改写的检索。"""
        rag = create_rag_pipeline(top_k=2)
        rag.add_documents(["test document"])
        result = rag.search("test", rewrite=True)
        assert result.rewritten_query is not None

    def test_clear(self):
        """测试清空。"""
        rag = create_rag_pipeline()
        rag.add_documents(["test"])
        assert rag.vector_store.count() > 0
        rag.clear()
        assert rag.vector_store.count() == 0

    def test_hybrid_search(self):
        """测试混合检索。"""
        rag = create_rag_pipeline(use_hybrid=True, top_k=2)
        rag.add_documents([
            "python programming",
            "java programming",
        ])
        result = rag.search("python")
        assert len(result.records) > 0
        assert result.metadata["use_hybrid"] is True


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
