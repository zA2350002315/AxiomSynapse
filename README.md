# AxiomSynapse

**会自己写「固化程序」的个人智能体工作台（Self-Compiling Agent Workbench）。**

*Compile verified AI-agent runs into reusable, parameterized, checkable workflows.*

> [快速开始](#快速开始) | [工作原理](#核心机制run-to-program) | [实测基准](#实测基准) | [任务交付与程序复用](./docs/task-lifecycle.md) | [API 参考](./docs/api/README.md) | [贡献指南](./CONTRIBUTING.md)

---

## 为什么做 AxiomSynapse？

当前的开源 Agent 工具大多落在两个极端：
- **纯 ReAct Agent**：每次遇到同类任务都从零探索、反复调用工具、重复消耗大量 Token，且结果不稳定；
- **静态工作流平台**：必须人工提前拖拽编排好每个节点，无法从日常对话中自然生长。

**AxiomSynapse 走中间路线（Run-to-Program）**：
1. 第一次你像平常一样自然对话让 Agent 把事做完；
2. 任务成功且产物校验通过后，引擎自动**蒸馏工具轨迹**（剔除探索性扫描、环境探针、写后自检等噪声）、**提取参数 Schema** 并内联替换脚本路径，沉淀为可复用的确定性程序；
3. 下次遇到同类需求（即使换了新文件或新参数），模型通过 Prompt 尾部的程序记忆目录自主调用 `program_call` 一次性复用，**动态校验新产物**，首次复用通过后自动毕业为正式可路由程序。

![AxiomSynapse 离线程序复用流程演示，使用脚本模型](docs/assets/program-reuse-demo.gif)

```bash
python scripts/run_golden.py --demo
```

---

## 核心机制：Run-to-Program

```text
用户需求 ──▶ 首次执行（标准 Agent 主循环：探索 + 工具执行 + 产出文件）
                │
                ▼ 自动轨迹蒸馏 & 智能参数化（零手动保存）
         剔除探索性 glob / 环境探针 / 写后自检 read_file
         提取 input_schema · 内联替换 shell/python 脚本路径 · 参数化 done 模板
         按 (工具链, 参数集合) 结构去重，原地强化
                │
                ▼ 下次同类任务（Prompt 尾部注入程序记忆目录，不破坏前缀缓存）
         模型调用 program_call(program_id, arguments={...})
                │
                ├─▶ 动态产物验收（校验新文件存在且非空）──▶ 首次通过自动毕业（重启保留）
                └─▶ 工具契约变化 / 验收失败 ──▶ 安全停用并回退主循环，绝不盲目重放写入
```

### 关键工程能力

- **全自动程序编译与复用**：零手动“保存/填关键词”步骤；自动蒸馏噪声步骤、参数化路径与脚本、合成节点支持 `tier="cheap"` 低成本模型路由。
- **程序库与复用可见化**：
  - 对话气泡内实时展示 **`⚡ 程序复用`** 徽章与 **`✦ 自动沉淀可复用程序`** 提示；
  - 侧边栏独立 **「程序库」** 视图，集中展示已沉淀程序、自动毕业状态、参数胶囊、累计验收次数、平均耗时及节点拓扑步骤流，支持一键复用、启停与删除。
- **精准代码与文件执行原语**：统一工作区路径解析、`read_file`、原子多处 `edit_file`（内置 `.py`/`.json` 语法校验）、`glob`、`grep`、统一 `shell`（大输出自动落盘）、轻量隔离 `subagent`（只读并行、写入串行）。
- **按需工具与 MCP 接入**：默认仅挂载核心工具（≤15 个），零 MCP 启动开销，通过 `activate_tools` 按需激活工具组或挂载外部 MCP Server。
- **三层长期记忆 & 人机协同安全**：原子事实/偏好 + 语义关联图 + 自动蒸馏摘要；敏感写操作与命令支持 HITL 审批门控。

---

## 实测基准

### 1. 真实业务验证（真实模型 + 真实账本）

高频场景采用「AxiomSynapse 真实运行质量日报」：读取真实 `data/ledger.db`，汇总 `2026-11-04` 的 268 条事件。普通 Agent 与程序复用各运行 10 次，失败与离群值均未剔除：

| 指标 | 普通 Agent | 程序复用 | 变化 |
|------|-----------:|---------:|-----:|
| 正确率 | 90% | **100%** | +10% |
| 中位耗时 | 65.258s | **53.516s** | -17.99% |
| P95 耗时 | 146.044s | **63.802s** | -56.31% |
| 平均 Token | 21,175.1 | **0** | -100% |
| 耗时变异系数 | 0.5123 | **0.0986** | 波动降 80.8% |

- 计入 1 次程序创作成本后，10 次复用的总耗时降低 **27.27%**，总 Token 降低 **87.35%**。
- 修复“每轮等待无关 MCP 重连”后，同一程序回归 3 次耗时 **0.810s / 0.528s / 0.674s**（全部正确、0 Token）。
- 公开复现：`python scripts/bench_real_ops_report.py --day 2026-11-04 --rounds 10 --demo-data`（调用已配置的真实模型）。

### 2. 五场景自编译参数化复用基准（零 API Key 可复现）

使用 `scripts/bench_self_compiling.py` 在 5 类高频文件/数据任务上端到端验证「ReAct 探索 → 自动轨迹蒸馏与去重 → 新文件参数化 `program_call` 复用 → 动态产物验收 → 自动毕业」完整闭环（每场景 5 轮，采用确定性脚本适配器模拟工具探索与复用轮次，用于验证机制正确性与轮次/Token 降幅）：

```bash
python scripts/bench_self_compiling.py --rounds 5
```

| 场景 | 原始工具步 → 蒸馏节点 | 自动毕业 | ReAct LLM 轮次 → 复用 | ReAct 均耗 Token → 复用 | Token 节省 | 通过率 |
|------|------------------------|----------|-----------------------|-------------------------|------------|--------|
| 文本行数与字数报告 | 4 → 2 | ✓ | 5.0 → 2.0 | 12,270 → 2,140 | **-82.6%** | 5/5 |
| 应用日志错误聚合 | 4 → 2 | ✓ | 5.0 → 2.0 | 14,020 → 2,525 | **-82.0%** | 5/5 |
| CSV 销售汇总报表 | 4 → 2 | ✓ | 5.0 → 2.0 | 13,270 → 2,360 | **-82.2%** | 5/5 |
| JSON 数据清洗转换 | 4 → 2 | ✓ | 5.0 → 2.0 | 12,770 → 2,250 | **-82.4%** | 5/5 |
| 结构化指标查询 | 4 → 2 | ✓ | 5.0 → 2.0 | 11,020 → 1,865 | **-83.1%** | 5/5 |

> 平均 Token 节省 **82.5%**，LLM 往返轮次从 5 轮降至 2 轮，5/5 场景均自动去重并在首次真实复用验收后自动毕业。

---

## 快速开始

### 本地启动（推荐）

```bash
# 1. 克隆并创建虚拟环境
git clone https://github.com/zA2350002315/AxiomSynapse.git
cd AxiomSynapse
python -m venv .venv
.venv\Scripts\activate      # Windows（Linux/macOS: source .venv/bin/activate）

# 2. 安装依赖
pip install --require-hashes -r requirements-lock.txt
pip install --no-deps -e .

# 3. 启动 Web 控制台（FastAPI + WebSocket）
python -m app.fastapi_server

# 4. 浏览器打开
# http://127.0.0.1:8765
```

首次接入模型：点击左下角 **「设置 → 模型列表 → + 新增模型」**，选择服务商并填入 API Key 与模型 ID 即可完成实测接入；也可直接运行 CLI：

```bash
ax "读取 demo.txt，统计行数和字数并写入 report.md"
ax --session cli-12345678 "继续上次的任务"
ax --list-sessions
ax   # 交互式 REPL
```

### Docker 启动

```bash
docker compose up -d
```

---

## 精简架构

整体采用**三层单核架构**（核心代码约 4.2 万行，前后端边界清晰）：

```text
┌─────────────────────────────────────────────────────────┐
│  frontend/          React 18 + TypeScript + Zustand     │
│  对话工作台 · 程序库 · 产物库 · 双列设置 · 浅/深双主题      │
└───────────────────────────┬─────────────────────────────┘
                            │ HTTP / SSE / WebSocket
┌───────────────────────────▼─────────────────────────────┐
│  app/api/ & app/agent_engine/                           │
│  ToolAgent · ProgramRegistry/Executor · Memory · MCP    │
└───────────────────────────┬─────────────────────────────┘
                            │ build_graph()
┌───────────────────────────▼─────────────────────────────┐
│  app/graph_runtime/ & synapse_agent/                    │
│  SynapseGraph 异步图内核 · 节点执行 · 审批门控 · 检查点    │
└─────────────────────────────────────────────────────────┘
```

### 目录结构

```text
AxiomSynapse/
├── synapse_agent/              # 零业务逻辑的异步图执行内核（SynapseGraph / LLM / Tools / Checkpoint）
├── app/
│   ├── program/                # 核心：程序工件 Schema、轨迹蒸馏/参数化、路由、相关性选型、执行器
│   ├── agent_engine/           # ToolAgent 编排、ProgramRegistryService、ProgramExecutionService
│   ├── graph_runtime/          # 图构建、LLM/Tool/Workflow 节点、上下文压缩与恢复
│   ├── tools_builtin/          # 精准代码/文件/Shell/Subagent/Program 内建原语
│   ├── mcp/                    # 按需挂载的外部 MCP Server 适配器
│   ├── memory/                 # 三层记忆（原子事实、语义关联图、蒸馏摘要）与会话检查点
│   ├── config/                 # 模型配置（models.json 单一真相源）与档位路由
│   ├── api/                    # FastAPI 模块化路由（chat / program / memory / mcp / models / artifacts）
│   └── fastapi_server.py       # 唯一 Web 入口
├── frontend/                   # React 18 + Vite + TypeScript 控制台（含程序库 / 产物库 / 双主题代码高亮）
├── scripts/                    # 基准评测（bench_self_compiling.py / bench_real_ops_report.py / run_golden.py）
├── deploy/                     # Docker / Helm 部署模板
└── tests/                      # 单元、集成与端到端回归测试
```

---

## 安全模型

默认面向**单机个人工作台**（`SA_HOST=127.0.0.1`）：
- **HITL 审批**：写文件、删除、Shell 命令等敏感操作默认挂起等待确认，可按需调整审批策略。
- **凭据隔离**：参数中疑似包含 API Key / Token / Cookie 的调用自动跳过程序收录，避免凭据落盘。
- **公网部署**：开启 `SA_SECURITY__ENABLE_AUTH=true` 并通过 `ax --create-admin` 创建管理员，配合 `.env.prod.example` 与反向代理 TLS 使用。详见 [SECURITY.md](./SECURITY.md)。

---

## 测试

```bash
# 后端核心与程序复用测试
python -m pytest tests/test_program_reuse_v2.py tests/test_program_selection.py tests/test_program_inputs.py tests/test_program_lifecycle.py -q

# 前端单测与生产构建
cd frontend && npm run build
node --test src/**/*.test.mjs

# 5 场景自编译复用对比基准（离线可跑）
python scripts/bench_self_compiling.py --rounds 5
```

---

## 技术栈 & 许可证

- **后端**：Python 3.11+ · FastAPI · Pydantic · LiteLLM · Official MCP SDK · SQLite
- **前端**：React 18 · TypeScript · Zustand · Vite
- **许可证**：[MIT](./LICENSE)
