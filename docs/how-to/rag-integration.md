# RAG 集成指南

## 1. 概述

AxiomSynapse 提供完整的 RAG (Retrieval-Augmented Generation) 流水线，支持：


* **多种分块策略**：固定长度、递归、Markdown 感知、语义分块

* **多种向量存储**：Memory（内存）、Chroma、Qdrant

* **多种重排序策略**：简单规则、交叉编码器、LLM 重排

* **混合检索**：向量检索 + BM25 关键词检索

* **查询改写**：原样、扩展、LLM 改写

## 2. 快速开始

### 2.1 创建 RAG 流水线


```
from app.rag import create_rag_pipeline

# 创建 RAG 流水线（使用默认配置）

rag = create_rag_pipeline(

    vector_store="memory",   # memory/chroma/qdrant

    chunker="recursive",     # fixed/recursive/markdown/semantic

    top_k=5,                 # 返回结果数

)

# 添加文档

rag.add_documents([

    "Python 是一种高级编程语言...",

    "机器学习是人工智能的一个分支...",

    "RAG (检索增强生成) 结合了检索和生成...",

])

# 检索

result = rag.search("什么是 RAG？")

print("检索到的上下文:", result.contexts)

print("改写后的查询:", result.rewritten_query)

print("检索结果数:", result.metadata["num_results"])
```

### 2.2 集成到 Agent


```
from app.agent_engine import ToolAgent

from app.rag import create_rag_pipeline

# 创建 RAG 流水线

rag = create_rag_pipeline(vector_store="memory", top_k=5)

rag.add_documents(["你的知识库文档..."])

# 创建 Agent

agent = ToolAgent()

# 在对话中使用 RAG

def chat_with_rag(question):

    # 1. 检索相关上下文

    rag_result = rag.search(question)

    context = rag_result.metadata["context_text"]

    # 2. 构建带上下文的提示词

    enhanced_prompt = f"""请根据以下上下文回答问题。

上下文：

{context}

问题：{question}

请基于上下文回答，如果上下文中没有相关信息，请说明。"""

    # 3. 调用 Agent

    result = await agent.run("session-1", enhanced_prompt)

    return result["reply"]
```

## 3. 分块策略

### 3.1 固定长度分块


```
from app.rag import create_chunker

chunker = create_chunker("fixed", chunk_size=512, overlap=50)

chunks = chunker.chunk("长文本内容...")

for chunk in chunks:

    print(f"位置: {chunk.start}-{chunk.end}, 长度: {len(chunk.text)}")
```

### 3.2 递归分块（推荐）


```
from app.rag import create_chunker

# 优先按段落分割，段落太大则按句子分割

chunker = create_chunker("recursive", chunk_size=512)

chunks = chunker.chunk("长文本内容...")
```

### 3.3 Markdown 感知分块


```
from app.rag import create_chunker

# 按 Markdown 标题分割，保留标题层级信息

chunker = create_chunker("markdown", chunk_size=1024)

chunks = chunker.chunk("# 标题1\n\n内容...\n\n## 标题2\n\n内容...")

for chunk in chunks:

    print(f"标题: {chunk.metadata.get('title')}, 层级: {chunk.metadata.get('level')}")
```

### 3.4 语义分块


```
from app.rag import create_chunker

from app.embed_client import get_embedder

# 需要嵌入模型支持

embedder = get_embedder()

chunker = create_chunker("semantic", chunk_size=512, embedder=embedder, threshold=0.75)

chunks = chunker.chunk("长文本内容...")
```

## 4. 向量存储

### 4.1 内存存储（测试 / 小规模）


```
from app.rag import create_vector_store

store = create_vector_store("memory")
```

### 4.2 Chroma（推荐生产使用）


```
from app.rag import create_vector_store

# 持久化模式

store = create_vector_store(

    "chroma",

    collection_name="my_collection",

    persist_directory="./data/chroma",

)
```

### 4.3 Qdrant（高性能 / 大规模）


```
from app.rag import create_vector_store

store = create_vector_store(

    "qdrant",

    collection_name="my_collection",

    url="http://localhost:6333",

)
```

## 5. 重排序策略

### 5.1 简单规则重排


```
from app.rag import create_reranker

reranker = create_reranker("simple", similarity_weight=0.5, keyword_weight=0.5)
```

### 5.2 交叉编码器重排


```
from app.rag import create_reranker

reranker = create_reranker(

    "cross_encoder",

    model_name="cross-encoder/ms-marco-MiniLM-L-6-v2",

)
```

### 5.3 LLM 重排


```
from app.rag import create_reranker

reranker = create_reranker(

    "llm",

    llm_client=my_llm_client,

    model="deepseek-chat",

)
```

## 6. 混合检索


```
from app.rag import create_rag_pipeline, HybridRetriever

from app.rag.vector_store import MemoryVectorStore

# 创建支持混合检索的 RAG 流水线

rag = create_rag_pipeline(

    vector_store="memory",

    use_hybrid=True,  # 启用混合检索

    top_k=5,

)

# 添加文档

rag.add_documents(["文档1", "文档2", "文档3"])

# 混合检索（向量 + BM25）

result = rag.search("查询文本")
```

**融合方法：**


* `weighted`：加权融合（默认，向量权重 0.6，关键词权重 0.4）

* `rrf`：Reciprocal Rank Fusion（基于排名的融合）


```
from app.rag.hybrid import HybridRetriever

hybrid = HybridRetriever(

    vector_store=store,

    embedder=embedder,

    fusion_method="rff",  # weighted/rrf

    rrf_k=60,

)
```

## 7. 查询改写


```
from app.rag import QueryRewriter

# 原样改写（默认）

rewriter = QueryRewriter("identity")

# 简单扩展（添加同义词）

rewriter = QueryRewriter("expand")

# LLM 改写（更智能的查询优化）

rewriter = QueryRewriter("llm", llm_client=my_llm_client, model="deepseek-chat")

# 使用

rewritten = rewriter.rewrite("如何学习 Python？")

print(rewritten)
```

## 8. 完整示例

### 8.1 知识库问答系统


```
from app.rag import create_rag_pipeline

from app.agent_engine import ToolAgent

class KnowledgeBaseQA:

    def __init__(self, documents):

        # 创建 RAG 流水线

        self.rag = create_rag_pipeline(

            vector_store="chroma",

            chunker="recursive",

            reranker="simple",

            use_hybrid=True,

            top_k=5,

        )

        self.rag.add_documents(documents)

        # 创建 Agent

        self.agent = ToolAgent()

    async def ask(self, question: str) -> str:

        # 1. 检索

        rag_result = self.rag.search(question, rewrite=True, rerank=True)

        context = rag_result.metadata["context_text"]

        # 2. 构建提示词

        prompt = f"""请根据以下知识库内容回答问题。

知识库内容：

{context}

问题：{question}

要求：

1\. 基于知识库内容回答

2\. 如果知识库中没有相关信息，请明确说明

3\. 引用相关的知识库片段"""

        # 3. 生成答案

        result = await self.agent.run("kb-qa", prompt)

        return result["reply"]

# 使用

documents = [

    "Python 是一种解释型、高级编程语言...",

    "RAG 是检索增强生成技术...",

    # ... 更多文档

]

qa = KnowledgeBaseQA(documents)

answer = await qa.ask("什么是 RAG？")

print(answer)
```

### 8.2 文档摘要系统


```
from app.rag import create_rag_pipeline, create_chunker

from app.agent_engine import ToolAgent

class DocumentSummarizer:

    def __init__(self):

        self.chunker = create_chunker("recursive", chunk_size=2000)

        self.agent = ToolAgent()

    async def summarize(self, document: str) -> str:

        # 1. 分块

        chunks = self.chunker.chunk(document)

        # 2. 逐块摘要

        summaries = []

        for i, chunk in enumerate(chunks):

            prompt = f"请总结以下内容（第 {i+1}/{len(chunks)} 部分）：\n\n{chunk.text}"

            result = await self.agent.run(f"summary-{i}", prompt)

            summaries.append(result["reply"])

        # 3. 汇总摘要

        combined = "\n\n".join(summaries)

        final_prompt = f"请综合以下各部分摘要，给出完整的文档摘要：\n\n{combined}"

        final_result = await self.agent.run("final-summary", final_prompt)

        return final_result["reply"]
```

## 9. 配置环境变量


```
# 向量存储

SA_VECTOR_BACKEND=memory  # memory/chroma/qdrant

SA_CHROMA_HOST=localhost

SA_CHROMA_PORT=8000

SA_QDRANT_URL=http://localhost:6333

# 嵌入模型

SA_EMBED_BACKEND=fastembed  # fastembed/ollama/openai-compat

SA_EMBED_MODEL_HF=BAAI/bge-small-zh-v1.5

# RAG 配置

SA_RAG_TOP_K=5

SA_RAG_CHUNK_SIZE=512

SA_RAG_CHUNK_OVERLAP=50
```

## 10. 最佳实践

### 10.1 分块策略选择


* **通用文档** → 递归分块（推荐）

* **Markdown 文档** → Markdown 感知分块

* **代码文件** → 固定长度分块（按语法结构）

* **语义相关内容** → 语义分块（需要嵌入模型）

### 10.2 向量存储选择


* **测试 / 开发** → Memory（内存）

* **中小规模生产** → Chroma（持久化，易部署）

* **大规模生产** → Qdrant（高性能，支持分布式）

### 10.3 重排序策略


* **性能优先** → 简单规则重排

* **质量优先** → 交叉编码器重排

* **复杂场景** → LLM 重排（成本较高）

### 10.4 混合检索


* **短查询** → 纯向量检索

* **长查询 / 专业术语** → 混合检索（向量 + BM25）

* **多语言** → 混合检索（BM25 对关键词更敏感）

## 11. 相关文档


* [架构详解](../architecture.md) - 了解 RAG 在整体架构中的位置

* [多智能体编排](./multi-agent.md) - 结合多智能体使用 RAG

* [自定义工具](./custom-tools.md) - 将 RAG 封装为工具

* [生产部署](./production-deployment.md) - 部署 RAG 系统

* [API 参考](../api/README.md) - 完整的 RAG API 文档