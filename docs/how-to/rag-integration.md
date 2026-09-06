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
from app.rag import create\_rag\_pipeline

\# 创建 RAG 流水线（使用默认配置）

rag = create\_rag\_pipeline(

&#x20;   vector\_store="memory",   # memory/chroma/qdrant

&#x20;   chunker="recursive",     # fixed/recursive/markdown/semantic

&#x20;   top\_k=5,                 # 返回结果数

)

\# 添加文档

rag.add\_documents(\[

&#x20;   "Python 是一种高级编程语言...",

&#x20;   "机器学习是人工智能的一个分支...",

&#x20;   "RAG (检索增强生成) 结合了检索和生成...",

])

\# 检索

result = rag.search("什么是 RAG？")

print("检索到的上下文:", result.contexts)

print("改写后的查询:", result.rewritten\_query)

print("检索结果数:", result.metadata\["num\_results"])
```

### 2.2 集成到 Agent



```
from app.agent\_engine import ToolAgent

from app.rag import create\_rag\_pipeline

\# 创建 RAG 流水线

rag = create\_rag\_pipeline(vector\_store="memory", top\_k=5)

rag.add\_documents(\["你的知识库文档..."])

\# 创建 Agent

agent = ToolAgent()

\# 在对话中使用 RAG

def chat\_with\_rag(question):

&#x20;   # 1. 检索相关上下文

&#x20;   rag\_result = rag.search(question)

&#x20;   context = rag\_result.metadata\["context\_text"]

&#x20;   # 2. 构建带上下文的提示词

&#x20;   enhanced\_prompt = f"""请根据以下上下文回答问题。

上下文：

{context}

问题：{question}

请基于上下文回答，如果上下文中没有相关信息，请说明。"""

&#x20;   # 3. 调用 Agent

&#x20;   result = await agent.run("session-1", enhanced\_prompt)

&#x20;   return result\["reply"]
```

## 3. 分块策略

### 3.1 固定长度分块



```
from app.rag import create\_chunker

chunker = create\_chunker("fixed", chunk\_size=512, overlap=50)

chunks = chunker.chunk("长文本内容...")

for chunk in chunks:

&#x20;   print(f"位置: {chunk.start}-{chunk.end}, 长度: {len(chunk.text)}")
```

### 3.2 递归分块（推荐）



```
from app.rag import create\_chunker

\# 优先按段落分割，段落太大则按句子分割

chunker = create\_chunker("recursive", chunk\_size=512)

chunks = chunker.chunk("长文本内容...")
```

### 3.3 Markdown 感知分块



```
from app.rag import create\_chunker

\# 按 Markdown 标题分割，保留标题层级信息

chunker = create\_chunker("markdown", chunk\_size=1024)

chunks = chunker.chunk("# 标题1\n\n内容...\n\n## 标题2\n\n内容...")

for chunk in chunks:

&#x20;   print(f"标题: {chunk.metadata.get('title')}, 层级: {chunk.metadata.get('level')}")
```

### 3.4 语义分块



```
from app.rag import create\_chunker

from app.embed\_client import get\_embedder

\# 需要嵌入模型支持

embedder = get\_embedder()

chunker = create\_chunker("semantic", chunk\_size=512, embedder=embedder, threshold=0.75)

chunks = chunker.chunk("长文本内容...")
```

## 4. 向量存储

### 4.1 内存存储（测试 / 小规模）



```
from app.rag import create\_vector\_store

store = create\_vector\_store("memory")
```

### 4.2 Chroma（推荐生产使用）



```
from app.rag import create\_vector\_store

\# 持久化模式

store = create\_vector\_store(

&#x20;   "chroma",

&#x20;   collection\_name="my\_collection",

&#x20;   persist\_directory="./data/chroma",

)
```

### 4.3 Qdrant（高性能 / 大规模）



```
from app.rag import create\_vector\_store

store = create\_vector\_store(

&#x20;   "qdrant",

&#x20;   collection\_name="my\_collection",

&#x20;   url="http://localhost:6333",

)
```

## 5. 重排序策略

### 5.1 简单规则重排



```
from app.rag import create\_reranker

reranker = create\_reranker("simple", similarity\_weight=0.5, keyword\_weight=0.5)
```

### 5.2 交叉编码器重排



```
from app.rag import create\_reranker

reranker = create\_reranker(

&#x20;   "cross\_encoder",

&#x20;   model\_name="cross-encoder/ms-marco-MiniLM-L-6-v2",

)
```

### 5.3 LLM 重排



```
from app.rag import create\_reranker

reranker = create\_reranker(

&#x20;   "llm",

&#x20;   llm\_client=my\_llm\_client,

&#x20;   model="deepseek-chat",

)
```

## 6. 混合检索



```
from app.rag import create\_rag\_pipeline, HybridRetriever

from app.rag.vector\_store import MemoryVectorStore

\# 创建支持混合检索的 RAG 流水线

rag = create\_rag\_pipeline(

&#x20;   vector\_store="memory",

&#x20;   use\_hybrid=True,  # 启用混合检索

&#x20;   top\_k=5,

)

\# 添加文档

rag.add\_documents(\["文档1", "文档2", "文档3"])

\# 混合检索（向量 + BM25）

result = rag.search("查询文本")
```

**融合方法：**



* `weighted`：加权融合（默认，向量权重 0.6，关键词权重 0.4）

* `rrf`：Reciprocal Rank Fusion（基于排名的融合）



```
from app.rag.hybrid import HybridRetriever

hybrid = HybridRetriever(

&#x20;   vector\_store=store,

&#x20;   embedder=embedder,

&#x20;   fusion\_method="rff",  # weighted/rrf

&#x20;   rrf\_k=60,

)
```

## 7. 查询改写



```
from app.rag import QueryRewriter

\# 原样改写（默认）

rewriter = QueryRewriter("identity")

\# 简单扩展（添加同义词）

rewriter = QueryRewriter("expand")

\# LLM 改写（更智能的查询优化）

rewriter = QueryRewriter("llm", llm\_client=my\_llm\_client, model="deepseek-chat")

\# 使用

rewritten = rewriter.rewrite("如何学习 Python？")

print(rewritten)
```

## 8. 完整示例

### 8.1 知识库问答系统



```
from app.rag import create\_rag\_pipeline

from app.agent\_engine import ToolAgent

class KnowledgeBaseQA:

&#x20;   def \_\_init\_\_(self, documents):

&#x20;       # 创建 RAG 流水线

&#x20;       self.rag = create\_rag\_pipeline(

&#x20;           vector\_store="chroma",

&#x20;           chunker="recursive",

&#x20;           reranker="simple",

&#x20;           use\_hybrid=True,

&#x20;           top\_k=5,

&#x20;       )

&#x20;       self.rag.add\_documents(documents)

&#x20;       # 创建 Agent

&#x20;       self.agent = ToolAgent()

&#x20;   async def ask(self, question: str) -> str:

&#x20;       # 1. 检索

&#x20;       rag\_result = self.rag.search(question, rewrite=True, rerank=True)

&#x20;       context = rag\_result.metadata\["context\_text"]

&#x20;       # 2. 构建提示词

&#x20;       prompt = f"""请根据以下知识库内容回答问题。

知识库内容：

{context}

问题：{question}

要求：

1\. 基于知识库内容回答

2\. 如果知识库中没有相关信息，请明确说明

3\. 引用相关的知识库片段"""

&#x20;       # 3. 生成答案

&#x20;       result = await self.agent.run("kb-qa", prompt)

&#x20;       return result\["reply"]

\# 使用

documents = \[

&#x20;   "Python 是一种解释型、高级编程语言...",

&#x20;   "RAG 是检索增强生成技术...",

&#x20;   # ... 更多文档

]

qa = KnowledgeBaseQA(documents)

answer = await qa.ask("什么是 RAG？")

print(answer)
```

### 8.2 文档摘要系统



```
from app.rag import create\_rag\_pipeline, create\_chunker

from app.agent\_engine import ToolAgent

class DocumentSummarizer:

&#x20;   def \_\_init\_\_(self):

&#x20;       self.chunker = create\_chunker("recursive", chunk\_size=2000)

&#x20;       self.agent = ToolAgent()

&#x20;   async def summarize(self, document: str) -> str:

&#x20;       # 1. 分块

&#x20;       chunks = self.chunker.chunk(document)

&#x20;       # 2. 逐块摘要

&#x20;       summaries = \[]

&#x20;       for i, chunk in enumerate(chunks):

&#x20;           prompt = f"请总结以下内容（第 {i+1}/{len(chunks)} 部分）：\n\n{chunk.text}"

&#x20;           result = await self.agent.run(f"summary-{i}", prompt)

&#x20;           summaries.append(result\["reply"])

&#x20;       # 3. 汇总摘要

&#x20;       combined = "\n\n".join(summaries)

&#x20;       final\_prompt = f"请综合以下各部分摘要，给出完整的文档摘要：\n\n{combined}"

&#x20;       final\_result = await self.agent.run("final-summary", final\_prompt)

&#x20;       return final\_result\["reply"]
```

## 9. 配置环境变量



```
\# 向量存储

SA\_VECTOR\_BACKEND=memory  # memory/chroma/qdrant

SA\_CHROMA\_HOST=localhost

SA\_CHROMA\_PORT=8000

SA\_QDRANT\_URL=http://localhost:6333

\# 嵌入模型

SA\_EMBED\_BACKEND=fastembed  # fastembed/ollama/openai-compat

SA\_EMBED\_MODEL\_HF=BAAI/bge-small-zh-v1.5

\# RAG 配置

SA\_RAG\_TOP\_K=5

SA\_RAG\_CHUNK\_SIZE=512

SA\_RAG\_CHUNK\_OVERLAP=50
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