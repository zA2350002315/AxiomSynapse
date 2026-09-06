# AxiomSynapse 文档

## 文档目录

### 入门指南



* [快速上手](./quickstart.md) - 5 分钟快速开始使用 AxiomSynapse

* [架构详解](./architecture.md) - 深入了解系统架构和核心模块

### 最佳实践 (How-to)



* [自定义工具](./how-to/custom-tools.md) - 学习如何创建和注册自定义工具

* [多智能体编排](./how-to/multi-agent.md) - 使用多种编排模式组合智能体

* [RAG 集成](./how-to/rag-integration.md) - 集成检索增强生成系统

* [生产部署](./how-to/production-deployment.md) - Docker/Kubernetes/ 裸机部署指南

* [故障排查](./how-to/troubleshooting.md) - 常见问题和解决方案

### API 参考



* [API 参考](./api/README.md) - 完整的 RESTful API 文档

## 核心功能

### 1. 图执行引擎



* 基于有向图的灵活执行流程

* 支持节点注册、路由、条件分支、循环

* Hooks、重试、检查点机制

* 节点闭包解耦，支持独立测试

### 2. 工具系统



* 内置工具集（文件操作、Shell、HTTP、数据库等）

* MCP (Model Context Protocol) 外部工具支持

* 自定义工具注册（装饰器方式）

* 工具缓存、熔断、安全审批

### 3. 记忆系统



* 短期记忆（会话历史）

* 长期记忆（跨会话知识）

* 语义检索（嵌入相似度）

* 记忆蒸馏（自动总结压缩）

### 4. 人机协同 (HITL)



* 敏感工具自动暂停审批

* 多种审批模式（default/approve\_all/reject\_all）

* 可配置的敏感工具名单

### 5. 多智能体编排



* 顺序编排（Sequential）

* 并行编排（Parallel）

* 辩论编排（Debate）

* 投票编排（Vote）

* 层级编排（Hierarchical）

* A2A 协议兼容（跨进程编排）

### 6. RAG 流水线



* 多种分块策略（固定长度 / 递归 / Markdown / 语义）

* 多种向量存储（Memory/Chroma/Qdrant）

* 多种重排序策略（简单规则 / 交叉编码器 / LLM）

* 混合检索（向量 + BM25）

* 查询改写（原样 / 扩展 / LLM）

### 7. 评估框架



* 数据集管理（JSONL 格式、版本化）

* 多维度指标（准确率 / 工具调用成功率 / 步数 / 延迟 / Token / 成本）

* 多种评分器（规则 / LLM / 人工）

* 并发评估运行

* 报告生成和对比

### 8. 生产部署



* Docker 多阶段构建

* Docker Compose 一键启动

* Kubernetes Helm Chart

* 健康检查（/healthz, /readyz）

* Prometheus 指标监控

* OpenTelemetry 分布式追踪

* 优雅停机

## 快速开始



```
\# 1. 克隆项目

git clone https://github.com/your-org/axiom-synapse.git

cd axiom-synapse

\# 2. 安装依赖

python -m venv .venv

source .venv/bin/activate  # Windows: .venv\Scripts\activate

pip install -r requirements.txt

\# 3. 配置环境变量

cp .env.example .env

\# 编辑 .env，配置 API 密钥

\# 4. 启动服务

python start_with_integrations.py

\# 5. 访问 Web 界面

\# 打开 http://localhost:8765
```

## 示例代码

查看 [examples 目录](../examples/) 获取可运行的示例：



* [简单对话](../examples/01_simple_chat.py)

* [工具调用](../examples/02_tool_calling.py)

* [多智能体编排](../examples/03_multi_agent.py)

* [RAG 检索](../examples/04_rag.py)

## 项目结构



```
axiom-synapse/

├── app/

│   ├── agent\_engine/      # Agent 引擎（Mixin 模式）

│   ├── graph\_runtime/     # 图执行引擎

│   ├── tools\_builtin/     # 内置工具集

│   ├── orchestration/     # 多智能体编排

│   ├── rag/               # RAG 流水线

│   ├── eval/              # 评估框架

│   ├── config.py          # 统一配置管理

│   ├── errors.py          # 统一错误处理

│   ├── health.py          # 健康检查

│   ├── metrics.py         # 指标监控

│   ├── graceful\_shutdown.py  # 优雅停机

│   └── server.py          # Web 服务入口

├── docs/                   # 文档

├── examples/               # 示例代码

├── deploy/                 # 部署配置

│   ├── Dockerfile

│   ├── docker-compose.yml

│   └── k8s/               # Helm Chart

├── tests/                  # 测试

└── requirements.txt        # 依赖
```

## 技术栈



* **语言**: Python 3.10+

* **Web 框架**: FastAPI / Uvicorn

* **LLM**: OpenAI 兼容 API（DeepSeek、通义千问、智谱等）

* **嵌入**: fastembed / Ollama / OpenAI 兼容

* **向量存储**: Memory / Chroma / Qdrant

* **配置**: Pydantic BaseSettings

* **测试**: pytest

* **部署**: Docker / Kubernetes

## 贡献

欢迎贡献代码、文档和示例！请查看 [贡献指南](./CONTRIBUTING.md) 了解详情。

## 许可证

本项目采用 MIT 许可证。