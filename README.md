# AxiomSynapse

**把经过验收的 Agent 执行轨迹编译成可复用程序。**

*Compile verified AI-agent runs into reusable, checkable workflows.*

> [快速开始](./docs/quickstart.md) | [任务交付与程序复用](./docs/task-lifecycle.md) | [API 参考](./docs/api/README.md) | [贡献指南](./CONTRIBUTING.md)

## 先看演示

![AxiomSynapse 离线程序复用流程演示，使用脚本模型](docs/assets/program-reuse-demo.gif)

```bash
python scripts/run_golden.py --demo
```

离线演示不需要 API 密钥；它验证首次执行、程序复用、输入变化失效和检查点恢复的流程，不代表真实模型的质量或速度。

## 它解决什么问题

首次由 Agent 完成任务后，系统自动收录本轮成功轨迹。机器验收通过的程序会自动启用；缺少可靠验收的结果会保留为不参与路由的候选。下次遇到匹配任务时复用程序并再次检查结果。输入、目录或工具契约变化会使程序失效，执行回到 Agent 流程；不会盲目重放可能已经发生的写入。

## 真实业务验证

高频场景采用“AxiomSynapse 真实运行质量日报”：读取真实 `data/ledger.db`，汇总 `2026-11-04` 的 268 条事件。普通 Agent 与程序复用各运行 10 次，失败和离群值均未剔除。

| 指标 | 普通 Agent | 程序复用 |
|------|-----------:|---------:|
| 正确率 | 90% | 100% |
| 中位耗时 | 65.258s | 53.516s |
| P95 耗时 | 146.044s | 63.802s |
| 平均 Token | 21,175.1 | 0 |
| 耗时变异系数 | 0.5123 | 0.0986 |

- 单次复用的中位耗时降低 17.99%；把一次程序创作成本计入 10 次复用，总耗时降低 27.27%，总 Token 降低 87.35%。
- 修复“每轮等待无关 MCP 重连”后，同一程序回归 3 次为 0.810s / 0.528s / 0.674s，全部正确且为 0 Token；中位耗时较修复前程序路径降低 98.74%。这 3 次是修复回归，不与前述 10+10 直接合并统计。
- 后端冷启动首次 MCP 健康探测的优化前记录约 71.573s；连接器初始化现限制为最多 4 个并发，优化后真实配置耗时尚未复测。

表格来源于本机真实账本；真实 `ledger.db` 不随仓库发布。公开复现实验可启动服务并配置模型后运行 `python scripts/bench_real_ops_report.py --day 2026-11-04 --rounds 10 --demo-data`。脚本会在 Git 忽略的 `build/` 下生成 12 条合成账本事件，完整比较仍调用真实模型并产生费用；合成结果不会复现上表数字，也不代表真实业务。报告写入 `data/eval_reports/real-business/`。Token 来自模型响应的用量字段，不等同于服务商账单。

多场景机制回归使用合成输入，不需要模型密钥：`python scripts/run_golden.py --offline --extended --min-pass 1`。扩展集覆盖 9 个场景；离线脚本模型只验证程序生命周期、输入失效、错误恢复和业务断言，不作为真实模型性能数据。评测细节见[任务交付与程序复用](docs/task-lifecycle.md)。

## 快速开始

```bash
# 1. 克隆 & 安装
git clone https://github.com/zA2350002315/AxiomSynapse.git
cd AxiomSynapse
python -m venv .venv
.venv\Scripts\activate  # Windows
pip install --require-hashes -r requirements-lock.txt
pip install --no-deps -e .

# 2. 配置
cp .env.example .env  # 填入 API 密钥

# 3. 启动（FastAPI + WebSocket，默认启用全部集成）
python -m app.fastapi_server

# 4. 打开 Web 控制台
# http://127.0.0.1:8765
```

首次接入模型：打开「设置 → 模型 → 新增模型」，选择服务商，填写 API Key 和模型 ID 后保存；保存前会发送一次简短的对话测试。也可以拉取模型列表并选择需要的模型。方舟 Plan 用户可选择「火山方舟 Plan（豆包）」预设；自定义服务可修改接口地址和高级接口类型。

添加后可在模型列表中选择默认模型，也可不设置默认值，在聊天时手动选择。编辑已有连接时密钥留空会沿用原密钥；如地址已被其他连接使用，修改密钥或接口类型请在连接管理中操作。

### 命令行

安装项目后可直接使用 `ax`，不需要先启动 Web 服务：

```bash
ax "帮我检查当前项目的依赖"
ax --session cli-12345678 "继续上次的任务"
ax --list-sessions
ax  # 进入交互模式；输入 /help 查看命令
```

单次对话会在标准错误输出会话 ID，之后可用 `--session` 继续。REPL 支持新建、列出、恢复、查看和清理会话，支持切换模型、查看配置、切换工作目录及执行本机 Shell 命令。需要人工确认的工具会显示参数并逐项询问；非交互输入默认拒绝。任务运行中按 `Ctrl+C` 中止并保留可恢复状态。Shell 命令以当前用户权限在本机执行。

## 核心能力

### 程序物化（Program Materialization）

项目最核心的差异化能力。把 Agent 执行过的成功轨迹编译为确定性程序，下次同类任务直接运行程序而非重新推理。

```
用户请求 → 首次执行（loop 模式，完整推理+工具调用）
         → 自动收录成功工具轨迹和文件验收基线
         → 机器验收通过则自动启用；否则保留为禁用候选
         → 相同任务 → 检查工作目录、输入和工具 → 复用程序 → 检查实际产物
         → 执行前发现变化 → 停用旧程序，重新走 loop 完成任务
         → 执行后验收失败 → 报告失败并停用，避免重复写入
```

- **自动收录与启用**：任务完成后自动收录成功轨迹；只读 JSON 结构验收通过，或文件/页面任务的本轮测试通过后自动启用，否则保留为不参与路由的候选；不重放写操作，显式编译仍可使用 producer
- **程序记忆检索**：已验收程序连同历史任务样例、前置条件和输入输出契约参与相关性召回；可用 `recall(source="program")` 显式查阅，启用程序自动路由后也会在任务上下文中自动召回；`source="all"` 同时检索事实与程序记忆
- **质量与速度反馈**：先按有足够样本的业务验收率选择；成功率相同或缺少业务样本时，再比较验收通过运行的平均耗时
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
- **联网搜索**：`search_web` 默认通过 `ddgs` 使用 Bing 后端，无需 API Key；这是第三方聚合/抓取路径，没有可用性 SLA，可能受 Bing 页面变化或限流影响。`tavily_search` 是独立工具，仍需配置 `TAVILY_API_KEY`。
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
| **原生 FastAPI 路由** | 原生路由模块化拆分，自动获得 OpenAPI 文档 / CORS / GZip / 异常处理 / Depends 鉴权 |
| **请求计时中间件** | X-Response-Time 头 + >2s [slow] 日志，慢请求自动进入健康面板 |

## 前端交互

- **可交互网页生成**：模型输出 ```app 代码块时，前端自动渲染为 sandbox iframe（支持 JS/CSS/内联资源），可刷新 / 查看源码 / 新标签页打开
- **任务面板**：查看执行进度、工具结果与文件产物；任务结束后程序会按机器验收结果自动收录，存在中断检查点时可从任务面板恢复。
- **流式优化**：流式输出期间渲染纯文本（避免每帧重新解析 Markdown），结束后自动切回 Markdown 渲染
- **全局快捷键**：Ctrl+K 命令面板 / Ctrl+, 设置 / Esc 关弹窗 / Enter 发送 / Shift+Enter 换行 / ↑↓ 输入历史
- **暗色模式**：暗色主题 + 微动效（面板淡入 / 消息滑入 / 按钮按下缩放 / 输入框聚焦光环）

## 安全模型与人机协同

当前默认安全模型是**单机单操作员**，不是开箱即用的公网多租户服务。服务默认监听 `0.0.0.0`，非回环 API 始终要求凭据；本机免登录仅在 `SA_SECURITY__ENABLE_AUTH=false` 时生效。仅本机使用时仍建议显式设置 `SA_HOST=127.0.0.1`。

- **HITL 审批**：默认模式下，写文件、删除、PowerShell、代码执行、外部技能执行等敏感工具会挂起，前端批准后才继续；`strict` 模式审批所有工具，`off` 模式会关闭这层保护。
- **远程权限**：JWT / API Key 认证和 admin / restricted 角色已接入；restricted 身份不能执行危险、写入或来源未声明为只读的工具，也不能访问共享会话、文件、RAG、评估和运维数据。远程自注册已关闭；在服务主机运行 `ax --create-admin`，用隐藏输入设置管理员密码后，再以该账号登录。该实例不提供跨用户会话隔离，不应把 restricted 账号当作独立租户。
- **资源上限**：默认每认证主体每分钟最多 100 个 API 请求（登录/刷新最多 10 次），每日最多 500,000 个模型 Token，进程内最多 4 个并发模型调用。可通过 `SA_SECURITY__RATE_LIMIT_PER_MINUTE`、`SA_SECURITY__DAILY_TOKEN_LIMIT`、`SA_SECURITY__MAX_CONCURRENT_LLM_REQUESTS` 调整；设为 `0` 可分别关闭对应限制。每日额度只统计模型服务返回的用量；缺少用量时会停止该主体当日后续模型调用。正在执行的并发调用可能使当日统计越过额度后才拦截后续调用，因此它不是严格的美元账单封顶。
- **输入隔离**：`<untrusted_data>` 注入防护和复述泄露门用于降低提示注入风险，不能替代操作系统级沙箱。
- **本地权限边界**：PowerShell 等工具获批后以服务进程权限运行。不要让不可信用户获得管理员凭据，也不要把工作目录指向敏感目录。
- **安全辅助**：PII / 敏感词检查目前是基础正则和示例词表；审计日志是可追加、可清理的 JSONL/内存记录。它们不是合规级内容审核或不可篡改审计。

公网部署至少要基于 `.env.prod.example` 开启 `SA_SECURITY__ENABLE_AUTH`，先运行 `ax --create-admin`，设置强 JWT/加密密钥，收紧 CORS 与 Host，关闭 API 文档和模型配置编辑，并在反向代理层增加 TLS 与请求体限制。安全漏洞通过 [安全报告流程](./SECURITY.md) 私密披露；版本支持范围见 [支持策略](./SUPPORT.md)。

## 部署模板

根目录 Compose 适合本地或受信网络快速启动；`deploy/` 提供更完整的 Docker Compose 与 Helm 模板。当前模板尚不能视为完成安全加固的生产方案。

> **当前构建防护**：`.dockerignore` 排除 `models.json`、`.env*`、`data/`（仅保留插件代码）、数据库、会话和工作目录。CI 会分别构建两份 Dockerfile，并扫描镜像层中的测试哨兵值。

```bash
# 本地 / 受信网络
docker compose up -d

# Kubernetes 模板
helm install axiom-synapse deploy/k8s
```

- 存活 / 就绪探针：`/api/health/live`、`/api/health/ready`
- Prometheus 指标：`/metrics`
- 优雅停机：SIGTERM → 停止接收 → 等待进行中任务 → 保存状态 → 退出
- `deploy/Dockerfile` 使用多阶段构建和非 root 用户；根目录快速启动镜像不具备同等加固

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

CI：GitHub Actions（Ubuntu + Python 3.13）；向 `main` / `master` push 或创建 Pull Request 时运行后端测试、前端构建、依赖审计，以及两份 Docker 镜像构建和层扫描。真实模型 Golden Set 仅手动触发并消耗 Token。

## 目录结构

```
axiom-synapse/
├── synapse_agent/          # 图执行内核（SynapseGraph），零业务逻辑
│   ├── core.py             #   内核：状态模型 / 节点注册 / 条件路由 / 异步主循环
│   ├── llm.py              #   LLM 适配门面（拆分至 llm_base / llm_openai / llm_claude / llm_router）
│   ├── tools.py            #   @tool 注册 + JSON Schema + safe_call
│   ├── nodes.py            #   基础节点（CoT / JSONFixer / ContextCompressor / HITL）
│   ├── checkpoint.py       #   状态快照持久化
│   └── tracer.py           #   可观测性（GraphTracer / OTLP 导出）
├── app/                    # 应用层（在 SynapseGraph 之上组装 Agent）
│   ├── api/                #   HTTP 路由子包（chat / chat_control / program / rag / orchestration / auth / ...）
│   ├── a2a/                #   A2A 互联协议（client / server / registry / inbox / mcp_server）
│   ├── mcp/                #   MCP 适配器与连接器管理
│   ├── memory/             #   三层记忆存储（store / schema / vectors / graph_profile）与会话持久化
│   ├── models/             #   多模型路由注册、本地推理、嵌入与生图配置
│   ├── infra/              #   基础设施（存储 / 沙箱 / 路径守卫 / 指标 / 日志 / WebSocket）
│   ├── services/           #   业务辅助服务（技能 / 插件 / 市场 / 定时任务 / 工件 / Worker）
│   ├── graph_runtime/      #   节点定义 + 图构建器（build_graph / nodes / workflow_nodes）
│   ├── agent_engine/       #   ToolAgent 封装 + services/ 显式组合协作服务
│   ├── tools_builtin/      #   内建工具
│   ├── tools_extra/        #   预构建工具集（web/db/email/calendar/git）
│   ├── orchestration/      #   多智能体编排
│   ├── collaboration_v2/   #   实时协作（Leader/研究员/分析师/写手）
│   ├── rag/                #   RAG 流水线
│   ├── eval/               #   评估框架
│   ├── durable_execution/  #   长任务持久化
│   ├── plugins/            #   插件系统
│   ├── security/           #   安全（认证 / API Key / 加密）
│   ├── program/            #   程序物化
│   ├── fastapi_server.py   #   FastAPI 唯一入口
│   └── bootstrap.py        #   全局状态初始化
├── frontend/               # 前端（React18 + TypeScript + Zustand + Tailwind，按域拆分 types/ / lib/api/ / store/console/）
├── src-tauri/              # Tauri 桌面端封装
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

- **语言**：Python 3.11+
- **核心依赖**：Pydantic / MCP / FastAPI / LiteLLM / HTTPX；依赖版本由 `requirements-lock.txt` 锁定
- **LLM 传输**：LiteLLM（OpenAI 兼容 / Anthropic 双协议）
- **Web 框架**：FastAPI（原生模块化路由；SSE 流式 + WebSocket 实时事件）
- **前端**：React 18 + TypeScript + Zustand + Vite（Markdown 懒加载 / 流式纯文本渲染 / 代码块复制 / 工具步骤内嵌 / 可交互网页渲染）
- **向量存储**：Memory / Chroma / Qdrant
- **测试**：pytest + pytest-asyncio

## 许可证

[MIT](./LICENSE)
