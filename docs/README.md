# AxiomSynapse 文档

> 把重复任务编译成带验收门的确定性程序。

## 文档目录

### 入门指南



* [快速上手](./quickstart.md) — 5 分钟快速开始

* [架构详解](./architecture.md) — 系统架构与核心模块

* [A2A 互联指南](./A2A-互联指南.md) — A2A 1.0.1 协议对接

### 最佳实践 (How-to)



* [自定义工具](./how-to/custom-tools.md) — 创建和注册自定义工具

* [多智能体编排](./how-to/multi-agent.md) — 5 种编排模式组合智能体

* [RAG 集成](./how-to/rag-integration.md) — 检索增强生成系统

* [生产部署](./how-to/production-deployment.md) — Docker/Kubernetes/ 裸机部署

* [故障排查](./how-to/troubleshooting.md) — 常见问题和解决方案

### API 参考



* [API 参考](./api/README.md) — 完整的 RESTful API 文档

### 部署



* [DEPLOY.md](./DEPLOY.md) — 生产部署指南（Docker /supervisor/systemd）



***

## 核心能力

### 程序物化（Program Materialization）

项目最核心的差异化能力。把 Agent 执行过的成功轨迹编译为确定性程序，下次同类任务直接运行程序而非重新推理。带验收门（pass^N）、账本摊销、腐烂检测。

### 图执行引擎（四层架构）

自研内核，零业务逻辑硬编码，纯异步：



* 内核引擎：SynapseState / SynapseGraph

* 工具与接口：ToolRegistry / LLMRouter

* 功能节点：CoTProcessor / JSONFixerNode / ContextCompressor

* 持久化：BaseCheckpointSaver / SQLite / Redis

### 工具系统（140+ 工具，按需加载）



* 内建工具（25 个）：grep\_code、read\_file、read\_file\_lines、write\_file、edit\_file、move\_file、delete\_file、glob\_files、create\_directory、powershell、code\_exec 等

* MCP 工具（137+ 个）：tavily、github、weather、context7、comfyui 等（filesystem 已由内建工具替代，默认不启动）

* 按需加载：默认只注入核心组，其他通过元工具激活

* 慢工具可见但警告：不硬过滤，描述前加警告

### 多智能体

统一入口，两种模式：**实时协作**（V2 卡片房间，Leader / 研究员 / 分析师 / 写手四角色并行分工，按角色收窄工具）+ **预定义编排**（Sequential/Parallel/Debate/Vote/Hierarchical）。A2A 远程互联独立保留。

### RAG 流水线

4 种分块 + 3 种向量存储 + BM25 混合检索，支持 PDF/DOCX/TXT/MD 文件上传与管理。

### Durable Execution

长任务持久化执行，崩溃后从检查点恢复，后台异步执行不阻塞对话。

### 上下文工程

摘要压缩（超阈值自动 LLM 蒸馏 ≤300 字摘要）+ 稳定锚裁剪 + 工具输出离线化（超长输出落盘 + read\_tool\_output 回读）+ 200K token 预算，前端实时用量进度条。

### 可观测性

GraphTracer（节点级耗时 + token 统计）+ OpenTelemetry + 结构化日志 + 会话回放 + Prometheus 指标 + WebSocket 事件总线（/ws 实时推送）。



***

## 快速开始



```
\# 1. 克隆项目

git clone https://github.com/zA2350002315/AxiomSynapse.git

cd AxiomSynapse

\# 2. 安装依赖

python -m venv .venv

.venv\Scripts\activate  # Windows

pip install -r requirements.txt

\# 3. 配置

cp .env.example .env  # 填入 API 密钥

\# 4. 启动（推荐：默认启用全部集成）

python launcher.py start        # 启动 / stop 停止 / restart 重启 / status 状态

\# 或直接：python start\_with\_integrations.py

\# 5. 访问 Web 控制台

\# http://127.0.0.1:8765
```

## 技术栈



* **语言**：Python 3.10+

* **核心依赖**：pydantic>=2.0 + mcp>=2（运行时核心仅这两个）

* **LLM 传输**：LiteLLM（OpenAI 兼容 / Anthropic 双协议）

* **Web 服务**：FastAPI（自动文档 / 中间件 / CORS / GZip / WebSocket）+ 通用 handler 适配器（原有 handler 零改动接入）

* **前端**：React 18 + TypeScript + Zustand + Vite

* **向量存储**：Memory / Chroma / Qdrant

* **测试**：pytest + pytest-asyncio（885+ 用例，含 E2E / 多轮 / 稳定性）

* **部署**：Docker / Kubernetes / Helm

## 许可证

MIT