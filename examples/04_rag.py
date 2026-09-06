"""
示例 4：RAG 检索增强生成

演示如何使用 SynapseAgent 的 RAG 流水线，包括文档分块、向量存储、检索和问答。
"""
from app.rag import (
    create_rag_pipeline, create_chunker, create_vector_store, create_reranker,
    QueryRewriter,
)


def main():
    # 1. 创建 RAG 流水线
    print("=" * 60)
    print("1. 创建 RAG 流水线")
    print("=" * 60)
    rag = create_rag_pipeline(
        vector_store="memory",   # memory/chroma/qdrant
        chunker="recursive",     # fixed/recursive/markdown/semantic
        reranker="simple",       # simple/cross_encoder/llm
        use_hybrid=True,         # 启用混合检索（向量 + BM25）
        top_k=5,
    )
    print("RAG 流水线创建成功")
    print()

    # 2. 添加文档
    print("=" * 60)
    print("2. 添加文档到知识库")
    print("=" * 60)
    documents = [
        """Python 是一种高级、解释型、通用的编程语言。
        它的设计哲学强调代码的可读性和简洁的语法。
        Python 支持多种编程范式，包括面向对象、命令式、函数式和过程式编程。
        Python 广泛应用于 Web 开发、数据科学、人工智能、自动化脚本等领域。""",

        """RAG (Retrieval-Augmented Generation，检索增强生成) 是一种结合了信息检索和文本生成的技术。
        RAG 的核心思想是：在生成回答之前，先从知识库中检索相关的文档片段，
        然后将这些片段作为上下文提供给大语言模型，帮助模型生成更准确、更相关的回答。
        RAG 可以有效减少模型的幻觉问题，提高回答的事实准确性。""",

        """机器学习是人工智能的一个分支，它使计算机能够从数据中学习，而不需要显式编程。
        机器学习算法可以分为三类：监督学习、无监督学习和强化学习。
        监督学习需要标注数据，用于分类和回归任务；
        无监督学习不需要标注数据，用于聚类和降维；
        强化学习通过与环境交互来学习最优策略。""",

        """SynapseAgent 是一个多智能体编排框架，支持多种编排模式。
        它提供了图执行引擎、工具系统、记忆系统、人机协同等核心功能。
        SynapseAgent 支持顺序、并行、辩论、投票和层级等多种编排模式，
        可以灵活地组合多个智能体完成复杂任务。""",
    ]

    num_chunks = rag.add_documents(documents)
    print(f"添加了 {len(documents)} 个文档，共 {num_chunks} 个文本块")
    print(f"向量存储中的记录数: {rag.vector_store.count()}")
    print()

    # 3. 检索测试
    print("=" * 60)
    print("3. 检索测试")
    print("=" * 60)

    queries = [
        "什么是 RAG？",
        "Python 有什么特点？",
        "机器学习有哪些类型？",
        "SynapseAgent 是什么？",
    ]

    for query in queries:
        print(f"\n查询: {query}")
        result = rag.search(query, rewrite=True, rerank=True)
        print(f"改写后的查询: {result.rewritten_query}")
        print(f"检索到 {len(result.records)} 个结果")
        for i, record in enumerate(result.records[:3]):
            print(f"  [{i+1}] 分数: {record.score:.3f}, 内容: {record.text[:80]}...")
    print()

    # 4. 分块策略演示
    print("=" * 60)
    print("4. 分块策略演示")
    print("=" * 60)
    long_text = "这是一段很长的文本。" * 50

    # 固定长度分块
    fixed_chunker = create_chunker("fixed", chunk_size=100, overlap=20)
    fixed_chunks = fixed_chunker.chunk(long_text)
    print(f"固定长度分块: {len(fixed_chunks)} 块，每块约 100 字符")

    # 递归分块
    recursive_chunker = create_chunker("recursive", chunk_size=200)
    recursive_chunks = recursive_chunker.chunk(long_text)
    print(f"递归分块: {len(recursive_chunks)} 块，每块约 200 字符")
    print()

    # 5. 重排序演示
    print("=" * 60)
    print("5. 重排序策略")
    print("=" * 60)
    print("可用的重排序策略:")
    print("  - simple: 简单规则重排（关键词 + 向量分数加权）")
    print("  - cross_encoder: 交叉编码器重排（需要 sentence-transformers）")
    print("  - llm: LLM 重排（使用 LLM 评分，成本较高）")
    print()

    # 6. 查询改写演示
    print("=" * 60)
    print("6. 查询改写")
    print("=" * 60)
    identity_rewriter = QueryRewriter("identity")
    expand_rewriter = QueryRewriter("expand")

    original_query = "如何学习 Python"
    print(f"原始查询: {original_query}")
    print(f"原样改写: {identity_rewriter.rewrite(original_query)}")
    print(f"扩展改写: {expand_rewriter.rewrite(original_query)}")
    print()

    print("=" * 60)
    print("RAG 示例完成！")
    print("=" * 60)


if __name__ == "__main__":
    main()
