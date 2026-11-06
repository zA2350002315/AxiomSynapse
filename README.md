# AxiomSynapse

**把重复任务编译成带验收门的确定性程序——不止提示注入，还能验收、能对账、能证伪。**

> [变更日志](./CHANGELOG.md) | [文档目录](./docs/README.md) | [快速开始](./docs/quickstart.md) | [API 参考](./docs/api/README.md)

## 核心流程

AxiomSynapse 面向可重复的智能体任务：先执行任务并检查实际结果，再将成功步骤保存为可复用程序。已检查的单步只读查询可自动保存为可传参程序，由主循环按本次目标选择、绑定参数并检查新结果。文件程序仍按原任务检查工作目录、输入和工具变化，执行后核验产物；失效时说明原因，已经发生的写操作不会自动重放。

评测包含隔离文件任务、代码修复、Markdown 报告和模拟临时读取故障。离线模式使用脚本模型验证机制；真实模型模式会产生费用。本轮执行中先生成再读取、且写入前确认不存在的产物，不再作为外部输入；旧程序可能需要重新完成任务并保存。评测覆盖范围及已知限制见[任务交付与程序复用](docs/task-lifecycle.md)。

```bash
python scripts/run_golden.py --offline --extended --min-pass 1  # 离线机制回归
python scripts/run_golden.py --extended --min-pass 0.8          # 真实模型，消耗 token
```

## 快速开始

```bash
# 1. 克隆 & 安装
git clone https://github.com/zA2350002315/AxiomSynapse.git
cd AxiomSynapse
python -m venv .venv
.venv\Scripts\activate  # Windows
pip install -r requirements.txt

# 2. 配置
cp .env.example .env  # 填入 API 密钥

# 3. 启动（FastAPI + WebSocket，默认启用全部集成）
python -m app.fastapi_server

# 4. 打开 Web 控制台
# http://127.0.0.1:8765
```

首次接入模型：打开「设置 → 模型 → 新增模型」，选择服务商，填写 API Key 和模型 ID 后保存；保存前会发送一次简短的对话测试。也可以拉取模型列表并选择需要的模型。方舟 Plan 用户可选择「火山方舟 Plan（豆包）」预设；自定义服务可修改接口地址和高级接口类型。

添加后可在模型列表中选择默认模型，也可不设置默认值，在聊天时手动选择。编辑已有连接时密钥留空会沿用原密钥；如地址已被其他连接使用，修改密钥或接口类型请在连接管理中操作。

## 核心能力

### 程序物化（Program Materialization）

项目最核心的差异化能力。把 Agent 执行过的成功轨迹编译为确定性程序，下次同类任务直接运行程序而非重新推理。

```
用户请求 → 首次执行（loop 模式，完整推理+工具调用）
         → 检查实际文件 → 保存成功工具轨迹和文件验收基线
         → 相同任务 → 检查工作目录、输入和工具 → 复用程序 → 检查实际产物
         → 执行前发现变化 → 停用旧程序，重新走 loop 完成任务
         → 执行后验收失败 → 报告失败并停用，避免重复写入
```

- **成功轨迹保存**：完成任务、检查文件后保存程序，不重放写操作；显式编译仍可使用 producer
- **实际产物验收**：连续通过声明的测试和文件内容检查，执行成功标记不能代替业务验收
- **registry**：程序注册、版本管理、腐烂检测、自动下线
- **预算护栏**：可为程序显式配置步数和时间预算；全局单工具时限默认不设置

完整操作和质量评测见[任务交付与程序复用](docs/task-lifecycle.md)。`scripts/run_golden.py` 默认使用已配置的真实模型，`--offline` 仅验证流程机制；报告记录成功率、误路由率、检查点恢复、失效处理、token 和耗时。

### 图执行引擎（分层架构）

自研内核，纯异步。**不是三套并行运行时，而是三层调用链**：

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
│  synapse_agent/core.py  SynapseGraph 图执行内核      │
│  (状态模型 / 节点注册 / 条件路由 / 异步主循环)         │
└─────────────────────────────────────────────────────┘
```

| 层 | 目录 | 职责 |
|----|------|------|
| **内核引擎** | `synapse_agent/core.py` | `SynapseState` 状态模型、`SynapseGraph` 节点注册/条件路由/异步主循环/步数熔断 |
| **节点与图构建** | `app/graph_runtime/` | 节点函数（llm/tool/branch/answer...）、`build_graph()` 组装节点路由、worker 子图 |
| **Agent 封装** | `app/agent_engine/` | `ToolAgent` 高层封装：会话管理、工具注入、守护门控、记忆、程序物化 |
| **工具与路由** | `synapse_agent/tools.py` / `llm.py` | `@tool` 注册 + JSON Schema；多模型路由（models.json 单一真相源） |
| **持久化** | `synapse_agent/checkpoint.py` | 状态快照，按 thread_id 恢复 |

> **关键**：三层共享同一个 `SynapseGraph` 内核。`graph_runtime` 和 `agent_engine` 不是独立执行引擎，而是在 `SynapseGraph` 之上组装节点和封装 Agent 生命周期。改节点逻辑改 `graph_runtime/nodes.py`，改 Agent 行为改 `agent_engine/` mixin，改内核执行语义才动 `synapse_agent/core.py`。

```python
from synapse_agent import SynapseGraph, SynapseState

app = SynapseGraph(state_schema=SynapseState)

@app.node("llm_reason", max_retries=2)
async def reasoning(state):
    # 调用 LLM，结果写入 state
    return state

@app.router("llm_reason")
async def route(state):
    return "__END__" if state.final_output else "fix_node"

app.set_entry_point("llm_reason")
state = await app.run(SynapseState(thread_id="task-1"))
```

### 工具系统

- **内建工具**：包括文件读写、代码搜索、PowerShell、HTTP 和数据库操作。
- **外部工具**：可连接 MCP 服务；具体工具和连接状态取决于当前配置与服务是否可用。
- **按需加载**：默认激活 `local` 工具组；其他已连接的组可按配置或 `enable_tool_group` 激活。线程级配置也可能调整可用范围。
- **查看当前状态**：`GET /api/tools` 返回注册工具、来源、启用状态和数量。注册或启用不代表外部服务一定可调用。
- **只读缓存**：符合缓存条件的只读调用可复用结果；具体行为受工具声明和运行状态影响。

### 多智能体编排

5 种编排模式 + 5 个预置角色，`clone_agent_for_role` 共享核心资源（registry/saver/memory/router）但隔离状态（active_groups/hitl_mode）：

| 模式 | 说明 |
|------|------|
| Sequential | A → B → C 顺序执行 |
| Parallel | A/B/C 并行，结果汇聚 |
| Debate | A/B 辩论，裁判裁决 |
| Vote | A/B/C 投票，多数决 |
| Hierarchical | Manager → Worker 层级管理 |

### RAG 流水线

- **4 种分块**：固定长度 / 语义 / 递归 / Markdown 感知
- **3 种向量存储**：Memory / Chroma / Qdrant
- **混合检索**：向量 + BM25 关键词
- **文档管理**：PDF/DOCX/TXT/MD 文件上传、分块、向量化、删除、重新索引
- **重排序**：交叉编码器 / LLM 重排

### Durable Execution

长任务持久化执行，崩溃后从检查点恢复：

- 任务状态机（pending → running → completed / failed）
- 每步自动 checkpoint，崩溃后恢复
- 后台异步执行，不阻塞对话
- 并发控制（默认 4 个并行任务）
- 完整 API：创建 / 查询 / 取消 / 恢复 / 列表

### 可观测性

- **GraphTracer**：节点级耗时 + token 统计 + 彩色日志
- **OpenTelemetry**：标准 OTLP/HTTP 导出，trace_id 贯穿全链路
- **结构化日志**：JSON 格式，带 thread_id / node_name / tool_name
- **会话回放**：完整记录每轮输入/输出/工具调用/耗时，可回放调试
- **Prometheus 指标**：请求量 / 延迟 / 错误率 / token 消耗 / 成本
- **WebSocket 实时事件总线**：日志 / HITL 审批 / agent 状态 / 会话变更 实时推送到前端，多标签页同步
- **运行健康面板**：`/api/health` 聚合统计（级别分布 / 最近错误 / 慢请求 / 工具失败率 / 缓存命中率），前端双 Tab（概览 + 原始日志）

## 工程化特色

这些是 AxiomSynapse 与其他框架的工程化差异：

| 特性 | 说明 |
|------|------|
| **请求幂等性** | 同一消息重复发送直接返回缓存结果（按 thread_id 分组 LRU），避免重复执行 |
| **收尾质量门** | 5 类检查合并单道守门：无端拒答 / 事实无证据 / 计划未完成 / 查了不引用 / 泄露 untrusted_data |
| **工具按需加载** | 按当前激活组注入工具 Schema，可按需激活已连接的其他组 |
| **慢工具警告** | 不硬过滤慢工具，描述前加警告，模型自己判断是否使用 |
| **写承诺门** | 确定性写校验，防止模型编造文件路径 |
| **上下文瘦身** | analyze 节点上游产出截断 6000 字符 + 历史 tool 消息丢弃，避免 33k 大请求超时 |
| **LLM 超时 180s** | 可配置（SA_LLM_TIMEOUT），程序编译走流式避免总时长超时 |
| **历史滑窗** | 自动裁剪旧消息，保证不拆散 assistant(tool_calls)/tool 配对 |
| **FastAPI 适配器** | 原有 `def handle_xxx(h, body)` handler 零改动接入 FastAPI，自动获得 OpenAPI 文档 / CORS / GZip / 异常处理 / Depends 鉴权 |
| **请求计时中间件** | X-Response-Time 头 + >2s [slow] 日志，慢请求自动进入健康面板 |

## 前端交互

- **可交互网页生成**：模型输出 ```app 代码块时，前端自动渲染为 sandbox iframe（支持 JS/CSS/内联资源），可刷新 / 查看源码 / 新标签页打开
- **任务面板**：查看执行进度、工具结果与文件产物；检查产物后可保存程序，存在中断检查点时可从任务面板恢复。
- **流式优化**：流式输出期间渲染纯文本（避免每帧重新解析 Markdown），结束后自动切回 Markdown 渲染
- **全局快捷键**：Ctrl+K 命令面板 / Ctrl+, 设置 / Esc 关弹窗 / Enter 发送 / Shift+Enter 换行 / ↑↓ 输入历史
- **暗色模式**：暗色主题 + 微动效（面板淡入 / 消息滑入 / 按钮按下缩放 / 输入框聚焦光环）

## 安全与人机协同

- **HITL 审批**：敏感工具自动挂起，前端审批后 resume
- **输入隔离**：`<untrusted_data>` 注入防护 + 复述泄露门
- **RBAC**：角色 / 权限 / 资源控制
- **API Key 管理**：创建 / 删除 / 轮换 / 配额
- **内容安全**：PII 检测 / 敏感词 / 有害内容过滤
- **审计日志**：所有操作不可篡改审计

## 生产部署

```bash
# Docker 一键启动
docker-compose up -d

# Kubernetes（Helm）
helm install axiom-synapse deploy/k8s/axiom-synapse
```

- 健康检查：`/healthz`、`/readyz`
- Prometheus 指标：`/metrics`
- 优雅停机：SIGTERM → 停止接收 → 等待进行中任务 → 保存状态 → 退出
- 多阶段 Docker 构建，非 root 用户

## 测试

```bash
python -m pytest tests/ -q
```

离线测试使用模拟模型；接口和聊天 E2E 可能需要运行中的服务或真实模型凭据。

覆盖：核心引擎（线性流 / 分支纠错 / 并发隔离 / 条件跳转 / 规划 / max_steps 熔断）+ 工具与 MCP（内建 HTTP/SQLite/沙箱 / 官方 SDK 适配）+ 记忆 / 审批 / 定时任务 / 程序运行时（验收门・腐烂检测・摊销）+ 前端 e2e + 核心聊天流程 E2E。

**测试类型：**
- 单元测试：`pytest tests/ -q`（请按环境准备测试依赖）
- 接口集成测试：`python scripts/test_all_apis.py`（66 个接口，需启动服务）
- 聊天流程 E2E：`pytest tests/e2e_chat_flow.py -v`（7 个，需启动服务 + API Key）
- Golden Set 评测：`python scripts/run_golden.py --extended --min-pass 0.8`（需要已配置的模型，可能产生费用）

CI：GitHub Actions（Ubuntu + Python 3.13），每次 push 自动运行单元测试。

## 目录结构

```
axiom-synapse/
├── synapse_agent/          # 图执行内核（SynapseGraph），零业务逻辑
│   ├── core.py             #   内核：状态模型 / 节点注册 / 条件路由 / 异步主循环
│   ├── llm.py              #   LLM 适配器（OpenAI 兼容 / Anthropic / DeepSeek / GLM / Qwen）
│   ├── tools.py            #   @tool 注册 + JSON Schema + safe_call
│   ├── nodes.py            #   基础节点（CoT / JSONFixer / ContextCompressor / HITL）
│   ├── checkpoint.py       #   状态快照持久化
│   └── tracer.py           #   可观测性（GraphTracer / OTLP 导出）
├── app/                    # 应用层（在 SynapseGraph 之上组装 Agent）
│   ├── graph_runtime/      #   节点定义 + 图构建器（build_graph / nodes / workflow_nodes）
│   ├── agent_engine/       #   ToolAgent 封装（session / tools / guard / memory / program mixin）
│   ├── tools_builtin/      #   内建工具
│   ├── tools_extra/        #   预构建工具集（web/db/email/calendar/git）
│   ├── orchestration/       #   多智能体编排
│   ├── collaboration_v2/    #   实时协作（Leader/研究员/分析师/写手）
│   ├── rag/                #   RAG 流水线
│   ├── eval/               #   评估框架
│   ├── durable_execution/  #   长任务持久化
│   ├── plugins/            #   插件系统
│   ├── security/           #   安全（认证 / API Key / 加密）
│   ├── program/            #   程序物化
│   ├── fastapi_server.py   #   FastAPI 唯一入口
│   ├── bootstrap.py        #   全局状态初始化
│   ├── llm_registry.py     #   多模型路由注册（models.json）
│   ├── models_config.py    #   models.json CRUD + 连接发现
│   ├── ws_manager.py       #   WebSocket 事件总线
│   └── ...
├── frontend/               # 前端（React18 + TypeScript + Zustand + Tailwind）
├── docs/                   # 文档
├── deploy/                 # 部署配置（Docker / Nginx）
└── tests/                  # 测试
```

## 评估框架

`app.eval` 提供数据集和评分器；任务闭环的独立评测脚本另行记录执行、路由和恢复结果：

- **闭环指标**：任务成功率 / 误路由率 / 脚本化检查点恢复 / 失效处理 / token 与耗时；金额取决于可用的计价数据
- **运行**：`python scripts/run_golden.py --extended --min-pass 0.8`（真实模型会产生费用）
- **CI**：`.github/workflows/golden.yml`，手动触发，自动上传报告

## 技术栈

- **语言**：Python 3.10+
- **核心依赖**：pydantic>=2.0 + mcp>=2（运行时核心仅这两个）
- **LLM 传输**：LiteLLM（OpenAI 兼容 / Anthropic 双协议）
- **Web 框架**：FastAPI（适配器模式，原有 handler 零改动；SSE 流式 + WebSocket 实时事件）
- **前端**：React 18 + TypeScript + Zustand + Vite（Markdown 懒加载 / 流式纯文本渲染 / 代码块复制 / 工具步骤内嵌 / 可交互网页渲染）
- **向量存储**：Memory / Chroma / Qdrant
- **测试**：pytest + pytest-asyncio

## 许可证

MIT
