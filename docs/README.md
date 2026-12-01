# AxiomSynapse WIKI

> 把重复任务编译成带验收门的确定性程序——不止提示注入，还能验收、能对账、能证伪。

## 快速导航

| 分类 | 文档 | 说明 |
|------|------|------|
| 🚀 入门 | [快速开始](./quickstart.md) | 5 分钟安装启动 |
| ✅ 任务交付 | [任务交付与程序复用](./task-lifecycle.md) | 检查实际产物、复用、失效处理与评测 |
| 🏗️ 架构 | [架构详解](./architecture.md) | 三层运行时 + 核心模块 |
| 🔧 开发 | [自定义工具](./how-to/custom-tools.md) | 创建和注册工具 |
| 🤖 多智能体 | [多智能体编排](./how-to/multi-agent.md) | 协作与编排模式 |
| 📚 RAG | [RAG 集成](./how-to/rag-integration.md) | 检索增强生成 |
| 🚢 部署 | [生产部署](./how-to/production-deployment.md) | Docker / K8s / 裸机 |
| 📦 样本 | [公开回归样本](./fixtures.md) | snapshots / replays 的来源与发布边界 |
| 🔍 排查 | [故障排查](./how-to/troubleshooting.md) | 常见问题 |
| 🔌 API | [API 参考](./api/README.md) | RESTful 接口文档 |
| 🔗 互联 | [A2A 互联指南](./A2A-互联指南.md) | A2A 1.0.1 协议 |
| ⚙️ 配置 | [配置指南](./配置指南.md) | models.json / 环境变量 |
| 📊 监控 | [可观测性](./observability.md) | 指标 / 日志 / 追踪 |
| 🧠 记忆 | [记忆架构](./memory_architecture_design.md) | 长期记忆设计 |
| 💾 恢复 | [异常恢复机制](./异常恢复机制.md) | 崩溃恢复 / 检查点 |
| 👥 协作 | [协作 V2 架构](./collab-v2-architecture.md) | 多智能体房间 |

---

## 项目概览

### 核心定位

纯异步 Agent 引擎 + Web 控制台（"Synapse 控制台"），交互参考 OpenAI Codex，支持对话/执行双模式、本地与云端模型并存。

### 技术栈

| 层 | 技术 |
|----|------|
| 后端 | FastAPI + uvicorn + 自研图运行时 |
| 模型 | litellm 统一接入（Ark / DeepSeek / 本地 llama.cpp） |
| 前端 | React 18 + Vite + TypeScript + zustand |
| 协议 | MCP / A2A 1.0.1 |
| 存储 | SQLite（会话/检查点）+ 文件系统 |

### 三层运行时（不是三套并行）

```
┌─────────────────────────────────────────────────────┐
│  app/agent_engine/     ToolAgent 高层封装            │
│  (session / tools / guard / memory / program mixin) │
└──────────────────────┬──────────────────────────────┘
                       │ 调用
┌──────────────────────▼──────────────────────────────┐
│  app/graph_runtime/    节点定义 + 图构建器            │
│  (nodes.py / workflow_nodes.py / build_graph)        │
└──────────────────────┬──────────────────────────────┘
                       │ 实例化 / 运行
┌──────────────────────▼──────────────────────────────┐
│  synapse_agent/         内核引擎（零业务逻辑）        │
│  (SynapseGraph / SynapseState / LLM / checkpoint)    │
└─────────────────────────────────────────────────────┘
```

**硬约束**：`graph_runtime` 不得 import `agent_engine`（单向依赖栈）。

### 核心能力

1. **程序物化** — 把成功轨迹编译为确定性程序，带验收门、账本摊销、腐烂检测
2. **图执行引擎** — 五类节点（planner → llm → tool → verify → final），数据驱动装配
3. **工具系统** — 25 个内建工具 + MCP 动态扩展，按需加载
4. **多智能体** — A2A 跨智能体委派 + collaboration_v2 房间协作
5. **RAG 与记忆** — 混合检索 + 长期记忆图谱
6. **安全** — API Key / RBAC / 审计日志 / 工具沙箱

### 当前状态

- **默认模型**：`ark/glm-5.3-flash`
- **测试**：844 passed, 1 skipped
- **CI**：GitHub Actions 自动运行
- **API 文档**：`http://127.0.0.1:8765/api/docs`

---

## 开发指南

### 启动项目

```bash
# 后端
.\.venv\Scripts\python.exe launcher.py start

# 前端开发（热重载）
cd frontend
npm run dev

# 前端构建（输出到 web/）
npm run build
```

### 常用命令

```bash
# 测试
.\.venv\Scripts\python.exe -m pytest tests/ -q

# 代码检查
.\.venv\Scripts\python.exe -m ruff check app/

# 重启后端
.\.venv\Scripts\python.exe launcher.py restart
```

### 目录结构

```
AxiomSynapse/
├── app/                    # 后端
│   ├── agent_engine/       # ToolAgent 高层封装
│   ├── graph_runtime/      # 节点定义 + 图构建
│   ├── tools_builtin/      # 内建工具
│   ├── security/           # 认证 / RBAC / 审计
│   ├── rag/                # RAG 检索
│   ├── collaboration_v2/   # 多智能体协作
│   └── fastapi_server.py   # 入口
├── synapse_agent/          # 内核引擎
├── frontend/               # 前端
│   └── src/
│       ├── components/     # UI 组件
│       ├── store/          # zustand 状态
│       └── lib/            # API / 工具
├── tests/                  # 测试
├── docs/                   # 文档（本目录）
├── models.json             # 模型配置
└── launcher.py             # 启动器
```

---

## 相关链接

- [GitHub 仓库](https://github.com/zA2350002315/AxiomSynapse)
- [变更日志](../CHANGELOG.md)
- [主 README](../README.md)
