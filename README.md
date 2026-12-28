# AxiomSynapse

**Rust 原生核心 + 对话/文件双时间线分叉实验室 + Codex 式多栏工作台。**

*A native Rust (`axum` + `tokio` + `rusqlite`) self-hosted Agent workbench with Conversation + Filesystem Dual-Timeline Time-Travel, Concurrent A/B Forking, and a Codex-style multi-pane UI.*

> [核心亮点](#核心亮点) | [双时间线分叉实验室](#双时间线分叉对比实验室) | [快速开始](#快速开始) | [架构设计](#架构设计) | [开发路线](#路线图)

---

## 核心亮点

### 1. 对话 + 文件双时间线「分叉对比实验室」（Fork Lab）
大多数 AI 编码工具只能“单线往前跑”，改歪了只能重来，想比对两种方案或多模型效果只能串行试错。

AxiomSynapse 在 Rust 引擎层内置了**内容寻址文件快照（SHA-256 Blob Store）与 SQLite 会话检查点联动机制**：
- **双时间线自动快照**：每轮对话前后自动记录「当前对话历史 + 当前工作区文件清单」，也支持随时手动打快照。
- **一键时间旅行还原**：任选历史快照，**对话上下文与本地工作区文件原子同步回滚**到那一刻。
- **双分支并发赛马（A/B Fork）**：从任意快照分叉出 2 个独立隔离沙箱（可分别指定不同模型或不同思路提示词），由 `tokio::spawn` 真正并发执行。
- **同屏 Diff 对比 & 一键采纳**：右侧 `Fork Lab` 面板并排展示两套方案的回答、耗时、Token、以及逐文件 Unified Diff，点一下「采纳此方案到工作区」即可直接落盘。

### 2. 纯 Rust 原生 Agent 引擎（`rust-core/`）
不套壳 LangChain / LangGraph，纯 Rust 编写（`axum` + `tokio` + `reqwest` + `rusqlite`）：
- **极速启动、低内存、可嵌桌面端**：毫秒级启动，内置 SQLite（零外部数据库依赖），同时作为库 crate（`synapse_core`）可直接嵌入 `src-tauri/` 打包为单文件桌面应用。
- **原生异步工具集**：内置 `read_file`、`write_file`、`edit_file`、`glob`、`grep`、`shell`，支持 SSE 逐字流式与思考过程（reasoning）流式输出。
- **三档实时审批权限（HITL）**：输入区底部直接切换，即时生效：
  - `始终审批`（`strict`）：每次工具调用前均暂停确认
  - `默认权限`（`default`）：只读自动放行，敏感写入/命令前审批
  - `完全控制`（`full`）：免审批直接执行，适合受信任的本地工作区

### 3. Codex 式极简多栏工作台
- **极简对话区**：无边框平铺正文、静默左侧细竖线执行过程折叠条、悬停纯图标操作栏。
- **聊天路径直达右侧面板**：对话中出现的本地文件路径与目录（如 `workspace_audit.md`、`src/main.rs`）自动识别为可点击链接，点一下直接在右侧 `Open File` 面板打开（`.md` 文件默认 Markdown 渲染预览，支持源码/编辑一键切换）。
- **平铺多栏 Workspace Dock**：支持右边缘拖出分屏与快捷键，内置 7 个原生面板：`Review`（Git Diff）、`Open File`、`Terminal`、`Browser`、`Side Question`、`Fork Lab`、`Plugins`。

---

## 双时间线分叉对比实验室

```text
当前工作区 + 会话历史
        │
        ▼ 自动/手动双时间线快照 (SQLite Checkpoint + SHA-256 Blob Store)
  [cp-xxxxxxxx] ──▶ 随时「时间旅行还原」（对话 + 本地文件同步回滚）
        │
        ├──▶ Branch A (隔离沙箱 A · 模型/提示词 A) ─┐
        │                                          ├─▶ tokio 并发执行
        └──▶ Branch B (隔离沙箱 B · 模型/提示词 B) ─┘
                                                   │
                                                   ▼
                            Fork Lab 同屏对比回复 + 文件 Unified Diff
                                                   │
                                                   ▼
                                       「一键采纳方案到工作区」
```

### 双时间线 API（`rust-core`）

| 接口 | 说明 |
|------|------|
| `GET /api/timeline/checkpoints?thread_id=...` | 查询会话的双时间线快照列表 |
| `POST /api/timeline/checkpoint` | 手动创建当前对话 + 工作区文件快照 |
| `POST /api/timeline/restore` | 原子时间旅行还原（对话 + 本地文件） |
| `POST /api/timeline/fork` | 从指定快照拉起双分支隔离并发 A/B 实验 |
| `GET /api/timeline/experiments?thread_id=...` | 查询分叉实验记录与文件级 Diff |
| `POST /api/timeline/adopt` | 将胜出分支的沙箱文件写入当前工作区 |

---

## 快速开始

### 环境要求
- **Rust 1.77+**（`cargo`，唯一后端运行时依赖——**零 Python 依赖**）
- **Node.js 20+**（仅修改前端时需要重新构建；仓库已内置编译好的 `web/`）

### 1. 启动原生 Rust 后端（推荐）

```bash
cd rust-core
# 默认监听 http://127.0.0.1:8765，自动读取根目录 .env 与 models.json
cargo run --bin synapse-server
```

Windows PowerShell：

```powershell
Set-Location rust-core
$env:SA_PROJECT_ROOT = (Resolve-Path ..).Path
cargo run --bin synapse-server
```

启动后浏览器访问 **`http://127.0.0.1:8765`** 即可使用：
1. 在「设置 → 模型」中配置任意 OpenAI 兼容模型（或直接沿用根目录 `models.json`）。
2. 打开右侧 `工作台 → Fork Lab` 即可体验双时间线快照、时间旅行还原与双分支并发 A/B 对比。

### 2. 前端开发与构建

```bash
cd frontend
npm install
npm run build        # 编译至 ../web/
node --test tests/*.test.mjs
```

### 3. 运行 Rust 单元测试 & 桌面端编译校验

```bash
cd rust-core && cargo test
cd ../src-tauri && cargo check
```

---

## 架构设计

```text
AxiomSynapse/
├── rust-core/              # 原生 Rust 核心引擎 (synapse-core crate + synapse-server)
│   └── src/
│       ├── lib.rs          # 库入口（供 CLI 与 src-tauri 直接进程内嵌入）
│       ├── main.rs         # 独立 HTTP/SSE/WS 服务入口
│       ├── timeline.rs     # 双时间线引擎（SHA-256 文件快照 / 回滚 / A/B Diff）
│       ├── agent.rs        # 异步 ReAct 循环 + 三档 HITL + 并发分叉执行器
│       ├── llm.rs          # 流式 LLM 客户端（token / reasoning / tool_calls / usage）
│       ├── tools.rs        # 原生工具集（read/write/edit/glob/grep/shell/remember/recall）
│       ├── memory.rs       # 原生 SQLite 长期记忆与摘要存储
│       ├── skills.rs       # 原生 SKILL.md 技能库管理
│       ├── mcp.rs          # 原生 MCP 服务器配置管理
│       ├── routes.rs       # Axum HTTP / SSE / WebSocket 路由
│       └── config.rs       # .env / models.json / hitl_config.json 配置层
├── src-tauri/              # Tauri 2 桌面壳（进程内直嵌 synapse-core，零外部 sidecar）
├── frontend/               # React + TypeScript + Vite Codex 式极简多栏工作台
│   └── src/components/
│       ├── MessageBubble.tsx           # Codex 极简平铺对话
│       ├── WorkspaceDock.tsx           # 平铺多栏工作台
│       ├── dock/DockForkLabPane.tsx    # 双时间线分叉对比实验室面板
│       └── input/ApprovalModeSelector.tsx  # 输入区三档审批选择器
└── web/                    # 前端构建产物（由 rust-core 直接托管）
```

---

## 路线图

- [x] **阶段 1**：`rust-core/` 独立 `axum` + `tokio` 引擎、流式 LLM、原生工具集、三档审批权限、双时间线快照/还原/并发 A/B 分叉实验室 + 前端 `Fork Lab` 面板
- [x] **阶段 2**：在 `rust-core/` 中完成原生模型增删/发现/测连、SQLite 长期记忆（`remember`/`recall`）、`SKILL.md` 技能库与 MCP 配置管理
- [x] **阶段 3**：将 `synapse-core` 直接进程内嵌入 `src-tauri/`，彻底移除全部 Python 后端代码与依赖，实现零 Python 纯 Rust 核心 + Tauri 桌面架构
- [ ] **阶段 4**：真 PTY 交互终端（`portable-pty` + `xterm.js`）、`tree-sitter` 毫秒级符号索引与跨平台 Release 安装包发布

---

## License

MIT
