# AxiomSynapse 架构重构设计：代码减半与单人极客强 Agent 内核

- **日期**：2026-12-14
- **分支**：`fix/dependabot-vulnerabilities`（或基于当前提交新开重构分支，由实施计划决定）
- **选定方案**：方案 A — 分层减法 + 强内核升级

---

## 1. 意图与背景（Why）

AxiomSynapse 当前总量约 **87,974 行代码（453 个源码文件）**：后端 Python 57,925 行（317 文件），前端 TypeScript/CSS 30,049 行（136 文件）。长期迭代带来了两个直接拖累体验的结构性问题：

1. **大量重复建设与边缘功能债**：
   - 多智能体并存 4 套（`collaboration_v2`、`orchestration`、`a2a`、`workers`）；
   - 任务/编排并存 3 套（`durable_execution` + 9 个前端任务面板、`program`、`automations`）；
   - 工具注册并存 3 套（`tools_builtin`、`tools_extra`、`mcp/plugins`），启动一次性塞给模型 **120+ 个工具**；
   - `app/` 根目录遗留 **81 个**历史转发 shim 文件；单人本地工作台背负了多租户 JWT/RBAC/API-Key、独立 `eval`、`rag`、`performance`、`replays`、`local_llm` 等重型模块；
   - 前端 `components/settings/`（7,331 行）与 8 份层层覆盖的 CSS（7,052 行，`extra.css` 单文件 4,755 行）频繁引发样式冲突与交互回归。
2. **核心 Agent 能力受限于噪声与缺陷**：
   - 120+ 重叠工具的 JSON Schema 消耗大量上下文、降低选工具准确率；
   - `app/tools_builtin/code.py` 中 `grep_code` / `read_file_lines` / `edit_file` / `glob_files` 将相对路径解析到了 `Path(__file__).resolve().parents[1]`（即 `app/`）而非 `sandbox._workdir()`，且 `grep_code` 硬编码 `--glob !workspace/**` 屏蔽了默认工作区；
   - 首轮强制走独立 `planner_node` 额外烧一次 LLM 往返与延迟；
   - 缺乏原子多块编辑、写后即时语法反馈与轻量隔离上下文子代理。

**核心目标**：聚焦「单人极客强 Agent 核心工作台」，在保留现有视觉风格、聊天体验、精准代码与文件执行、自动程序复用、长期记忆与 MCP 按需接入的前提下，**将总代码量砍掉 ≥50%（8.8 万行 → ≤4.2 万行）**，并把全部复杂度预算投入 Agent 核心推理与执行能力跃升。

---

## 2. 目标、非目标与反目标

### 目标（Goals）
- **代码减半**：产品源码总量（`app/` + `synapse_agent/` + `frontend/src/`）从 ~88,000 行降至 **≤42,000 行（净减 ≥50%）**，文件数从 453 降至 **≤210**。
- **工具收敛与按需扩展**：默认暴露给 LLM 的核心工具收敛至 **~12 个正交高组合原语**；MCP 服务器默认仅在系统提示中提供精简目录，按需激活工具组，默认单轮工具 Schema token 消耗降低 ≥70%。
- **代码/文件执行质变**：修复工作目录解析分裂，升级 `read_file` / `edit_file`（多块原子替换 + 统一 diff + 即时语法校验）/ `grep` / `glob` / `shell`（统一执行器 + 大输出落盘按行回读）。
- **直通推理 + 并行执行 + 隔离委派**：移除默认首轮强制 `planner_node` 额外往返；只读工具批次并发执行；提供单一轻量 `subagent` 工具支持隔离上下文探索与并行 fan-out。
- **自动程序复用与记忆更强更稳**：保留并深化零配置全自动程序沉淀/参数化/语义复用与非阻塞向量记忆。
- **前端精简稳定**：设置页从 10 组 27 面板收敛到 **4 个核心面板**（模型 / MCP 连接器 / 记忆 / 系统与日志），清理所有死状态与被裁模块的死 CSS。

### 非目标（Non-Goals）
- 不支持多租户 SaaS 登录、角色权限（RBAC）、外部 API Key 商业计费与配额管理（保留单人本机默认免登录 + 可选 `SA_API_TOKEN` 简易保护）。
- 不保留独立的多智能体群聊房间（`collaboration_v2`）、编排器（`orchestration`）、跨实例 A2A 协议（`a2a`）或独立自定义 Worker 管理 UI。
- 不保留独立的持久化长程任务状态机（`durable_execution`）、定时任务调度器（`automations`）、RAG 文档知识库（`rag`）、评估框架（`eval`）、会话回放（`replays`）、独立插件市场（`plugins`/`market`）和内置 llama.cpp 管理（`local_llm`）。
- 不重做前端视觉皮肤（严格保留当前浅/深色样式体系）。

### 反目标（Anti-Goals）
- **不得破坏已有用户数据**：现有 `data/memory.db`、`data/checkpoint.db`（历史会话）、`models.json`、`runtime_settings.json`、`mcp_servers.json`、`programs/*.json` 必须可直接读取兼容，不要求清空重建。
- **不得破坏全自动程序复用体验**：严禁重新引入手动「启用程序 / 编辑关键词」按钮；保持零配置自动沉淀与自动路由。
- **不得引入默认每日 Token 限额**：保持 `daily_token_limit = 0`（默认不限额）与 `/api/health` 豁免限流。
- **不得裸删不测**：每个裁撤与升级里程碑都必须保持前后端测试、类型检查、生产构建与核心交互验收全部通过。

---

## 3. 备选方案对比（Approaches）

| 方案 | 做法 | 代码减幅 | 优点 | 代价 |
|---|---|---:|---|---|
| **方案 A（选定）：分层减法 + 强内核升级** | 在现有架构骨架上分阶段整块裁撤重复/边缘模块，收敛前端设置与 CSS，再重构工具原语与执行闭环 | **~52%–57%**（~8.8w → ~3.8–4.2w 行） | 保留已打磨的流式/同步/审批/虚拟滚动/原 UI 风格与全部历史数据；每阶段可测可上线；风险可控 | 保留 `SynapseGraph` 基础壳与精简后的 CSS 基座，不会极限压到 2 万行以内 |
| 方案 B：极简微内核重写 | 弃用 `SynapseGraph` 与全部现有 CSS，从零重写单循环引擎和前端 | ~75%（→ ~2w 行） | 历史包袱彻底清零 | 工期长、测试全迁移、极易重踩流式中断/跨标签同步/审批恢复等边界坑 |
| 方案 C：外科手术式提能 | 仅删 shim 与关闭冗余工具，不深删前端设置与大块模块 | ~25%–30% | 最快看到 Agent 变强 | 无法达到代码减半目标，前端与维护债依旧沉重 |

**选择理由**：方案 A 同时满足「代码量减半」与「单人极客强 Agent 核心」两个目标，且最大化复用已经验证稳定的底层基础设施与数据格式。

---

## 4. 目标架构设计

### 4.1 后端裁撤与收拢清单（目标：57.9k → ≤26k 行）

#### 整块移除的后端模块
| 模块 / 路径 | 现行数 | 处置说明 |
|---|---:|---|
| `app/*.py` 根目录 81 个转发 shim | ~425（81 文件） | 删除全部 shim，全仓 import 改为规范子包路径（仅保留 `app_paths.py`、`bootstrap.py`、`fastapi_server.py`、`__init__.py`） |
| `app/collaboration_v2/` + `app/api/collab.py` | ~3,200 | 整块移除（由单一轻量 `subagent` 工具取代内部隔离委派） |
| `app/orchestration/` + `app/api/orchestration.py` | ~1,177 | 整块移除 |
| `app/a2a/` + `app/api/a2a.py` | ~1,164 | 整块移除，同时移除 `FORCE_APPROVE` 中的 `a2a_delegate` 与消息里的 A2A 委派分支 |
| `app/services/workers_mgr.py` + `app/services/agent_worker.py` | ~374 | 整块移除 |
| `app/durable_execution/` + `app/api/durable.py` + `app/services/tasks.py` + `app/tools_builtin/tasks.py` | ~2,888 | 整块移除（聊天 + 自动程序复用覆盖全部任务场景） |
| `app/services/automation_store.py` + `app/services/scheduler.py` | ~310 | 整块移除，同时移除 `tools_builtin/extras.py` 中的 `automation_*` 工具 |
| `app/rag/` + `app/api/rag.py` | ~2,193 | 整块移除（代码/文档检索走 `grep` / `read_file` + 长期记忆 + MCP） |
| `app/eval/` + `app/api/eval.py` | ~1,512 | 整块移除 |
| `app/performance/` | ~769 | 整块移除 |
| `app/plugins/` + `app/services/plugin_lib.py` + `app/services/market_lib.py` + `app/api/market.py` | ~1,325 | 整块移除（扩展统一走 MCP 服务器 + `skills/`） |
| `app/tools_extra/` | ~1,867 | 整块移除（24 个重复 web/db/file/git/api 工具） |
| `app/security/` + `app/api/auth.py` + `app/api/security.py` | ~2,096 | 移除 JWT 登录、用户表、API Key 管理、RBAC 权限树；在 `app/infra/http_utils.py` 中保留 ~80 行轻量本机安全中间件（CORS、可选 `SA_API_TOKEN` 校验、本地限流与 `/api/health` 白名单） |
| `app/services/integration.py` + `app/services/graph_export.py` + `app/services/builtin_tools.py` | ~722 | 移除胶水层与死转发；存活模块直接在 `bootstrap.py` 清晰装配 |
| `app/infra/metrics.py` + `app/infra/tracing.py` + `app/infra/structured_logging.py` + `app/infra/graceful_shutdown.py` | ~1,117 | 精简可观测层：保留 `log_ring.py` + `logging_config.py` + `health.py` + `synapse_agent/tracer.py`（执行轨迹与 token 用量）+ `app/infra/ledger.py`（`GraphLedger` 服务于程序复用的摊销与成本曲线，**保留**）；移除 Prometheus / OTEL 分布式追踪 / 重复结构化日志 |
| `app/models/` 中本地 `llama.cpp` 进程管理器与对应 API | ~600 | 移除 `local_llm` 管理与路由，保留 OpenAI / Anthropic / 自定义兼容接口（Ollama/vLLM 仍可直接作为普通 OpenAI 兼容连接接入） |
| `app/api/observability.py` 中 replays / tool-locks / perf 接口 | ~300 | 保留 `/api/logs`、`/api/health*`、`/api/client-error`、`/api/context/stats` |

#### 保留并强化的后端核心目录
```
app/
├── app_paths.py / bootstrap.py / fastapi_server.py
├── config/          # 统一配置与 models.json 管理（删掉已裁模块的 config 段）
├── api/             # chat, chat_control, sessions, session_recovery, files, models, mcp, memory, program, skills, artifacts, snapshots, health
├── agent_engine/    # 精简 ToolAgent 与 program_registry / program_executor / session_io
├── graph_runtime/   # 直通式核心图：llm_node / tool_node / verify_node / approval / final_node + program_bridge（含 start/llm_call/branch/answer）
├── tools_builtin/   # ~12 个核心正交原语（code.py / shell.py / web.py / subagent.py / memory.py / skills.py / program.py）
├── mcp/             # MCP 客户端连接器与按需组激活
├── memory/          # SQLite 长期记忆 + 语义检索（含非阻塞向量回填缓存）
├── program/         # 全自动程序沉淀、参数化、合成、语义检索与验收
├── models/          # 模型路由、配置读写与按需生图后端
├── services/        # artifacts, file_ingest, skills_lib, injection, hitl_config, settings_store, state_schema, structured, tool_args, write_ops
└── infra/           # errors, health, http_utils, ledger(GraphLedger), log_ring, logging_config, sandbox, storage, ws_manager
synapse_agent/       # core, llm_base/openai/claude/router, tools, checkpoint, tracer, keys（保持轻核）
```

---

### 4.2 智能体核心能力跃升设计（100x 体验升级）

#### 支柱 1：工具收敛与精准化（120+ → ~12 个核心原语 + MCP 按需发现）

首先修复 `app/tools_builtin/code.py` 中相对路径解析到 `app/` 且 ripgrep 排除 `workspace/` 的严重缺陷：所有文件与搜索原语统一经由单一路径解析器 `resolve_workspace_path(path)` 解析（相对路径一律基于当前 `sandbox._workdir()`，支持 `~` 与绝对路径，并沿用 `read_jail` 安全守卫）。

**默认注入给 LLM 的核心工具集（精简、正交、零重名）**：

| # | 工具名 | 能力与升级点 | 读/写 |
|---|---|---|---|
| 1 | `read_file` | 合并原 `read_file` + `read_file_lines`：支持可选 `start_line`/`end_line`（默认整文件 ≤300 行或窗口 250 行），输出统一带行号与总行数，避免模型在两个读工具间犹豫 | 只读 |
| 2 | `edit_file` | 升级支持**单处替换或原子多块 `edits: [{old_text, new_text}]`**；写前自动快照；匹配失败时返回最近似行号提示；写回后**返回紧凑 unified diff** 并**自动执行零依赖语法检查**（`.py` 用 `ast.parse`、`.json` 用 `json.loads`） | 写（快照） |
| 3 | `write_file` | 创建/覆盖文件（自动建父目录 + 写前快照 + 自动语法检查） | 写（快照） |
| 4 | `file_ops`（或保留 `move_file` / `delete_file`） | 保留快照保护的移动/删除（`delete_file` 支持 `dry_run`/`recursive`）；目录创建并入 `write_file` 或 `shell` | 写（快照） |
| 5 | `grep` | 替换 `grep_code`：优先本机 `rg`，默认搜索 `sandbox._workdir()`（**移除 `!workspace/**` 屏蔽**），新增 `context_lines`（`-C`）与 `files_only` 模式，自动跳过 `.git/node_modules/.venv/__pycache__/web` | 只读 |
| 6 | `glob` | 替换 `glob_files`：基于 `sandbox._workdir()`，按修改时间倒序返回相对路径 | 只读 |
| 7 | `shell` | 合并 `powershell` + `code_exec` 为单一强执行原语（Windows 用 PowerShell/CMD，Unix 用 bash，可选 `python` 代码片段快捷模式）：默认 `cwd = sandbox._workdir()`，明确返回 `exit_code`、`stdout`、`stderr`、`duration_ms`；输出超过 8KB 自动落盘到 `tool_outputs/` 并返回头尾预览 + 精确 `read_file` 路径与行范围，支持超时与流式取消 | 写/执行 |
| 8 | `web_fetch` / `web_search` | 轻量网页抓取（HTML → 干净正文）与内置搜索：在 M1 删除 `tools_extra` 前将 `tavily_search`（沿用 `TAVILY_API_KEY`）迁移进 `app/tools_builtin/web.py`，并**停止默认自动挂载重复的 `tavily` MCP 服务器** | 只读 |
| 9 | `subagent` | **单一轻量隔离上下文子代理**（取代原 4 套多智能体）：支持 `tasks: [{role, prompt, mode: "readonly" \| "write"}]` 单发或并行 fan-out；子代理拥有独立干净上下文、仅拿核心工具、最大步数受控、默认不污染主会话历史，只返回结构化结论与改动文件清单。**[设计拍板]**：① HITL 审批在父级 `subagent(mode="write")` 调用处**一次性门控**，批准后子代理在其步数预算内自主写改（`readonly` 免审批）；② 同批次多个 `readonly` 任务并发执行，多个 `write` 任务**串行**操作共享工作区（不做 worktree 合并复杂度）；③ 子代理同步返回结构化结果，直接复用现有 `ExecutionGraph`/`ExecutionPanel` 工具步展示，不新增独立流式协议 | 视模式 |
| 10 | `program_call` & `program_inspect` | 保留全自动程序复用接口（带参数绑定、动态 `llm_call` 合成与验收反馈） | 视程序 |
| 11 | `memory` | 合并精简记忆读写（主动记住关键事实/偏好 + 语义召回） | 读/写 |
| 12 | `activate_tools` & `load_skill` | **渐进式能力发现（统一覆盖 MCP 组与本地可选扩展组）**：**[设计拍板]** ① 启动时**全部 MCP 服务器**与本地可选扩展组（`image`: `image_gen`/`list_image_backends`；`skills_extra`: `read_skill_file`/`run_skill_script`）默认只向稳态系统目录暴露一行摘要，**不把 92 个 MCP Schema 塞进默认请求**（兼容忽略旧 `runtime_settings.json` 的 `active_tool_groups` 自动全量展开，UI 的 `AbilityPane` 改为控制服务器启停与可选单个「常驻置顶」）；② `activate_tools(group)` 按**会话级（`thread_id`）**生效而非污染全局，保护跨会话缓存前缀；③ **移除默认自动挂载的 `@modelcontextprotocol/server-filesystem`** 与 `run_mixin.py` 中「0 MCP 启动即报错」的强依赖，支持纯内置工具离线秒启 | 只读 |

> 兼容性说明：现有 `programs/*.json` 与回归测试若引用 `read_file_lines` / `grep_code` / `glob_files` / `powershell` / `code_exec`，在工具执行层提供薄别名映射（不向 LLM 重复暴露 Schema），确保历史程序与已有脚本不断裂。

#### 支柱 2：直通式执行引擎与真正并行执行
- **彻底移除 `planner_node` 与 `fan_node`（[设计拍板]）**：现代前沿模型在原生 `llm_node` 首轮即可直接思考并发起工具调用。直接删除 `planner_node`、`fan_node`、`PlannerOutput`、`PLANNER_PROMPT` 与 `enable_planning` 双轨路径（净减 ~600 行），每轮新对话直接省掉 1 次完整 LLM 往返（减少 2–5 秒延迟和双倍 prompt 消耗）；连续失败自愈改为在 `llm_node` 内联注入 `recovery_feedback`，并行探索由 `subagent` 承接。
- **消除 `graph_runtime` 的巨型 `deps` 字典中转 & 明确程序节点兼容边界（[设计拍板]）**：将 `graph_runtime/__init__.py` 中 50+ 个闭包注入项收敛为强类型 `NodeContext` 属性与直接模块调用。保留 `verify_node`（服务于程序与工具后置检查）以及轻量确定性工作流节点（`start`/`llm_call`/`branch`/`answer`），仅删除依赖已裁模块的 `knowledge`（RAG）和 `code` 节点；旧 `programs/*.json` 若引用已裁工具（如 `demo-flow.json` 里的 `automation_create`），执行时返回明确降级/废弃错误而不崩溃。
- **真正并行只读批次**：当单轮 LLM 返回多个 `tool_calls` 时，自动识别无副作用的只读工具（`read_file`、`grep`、`glob`、`web_fetch`、`program_inspect`、只读 `subagent`）通过 `asyncio.gather` 并发执行，写操作/需审批操作保持串行安全边界。
- **大输出落盘可回读**：所有超过阈值（默认 8,000 字符）的工具输出统一写入会话临时目录，回填给模型「前 2,500 字符 + 省略行数 + 后 1,500 字符 + 完整文件路径与行号」，模型可直接 `read_file(path, start_line, end_line)` 精读，不丢信息也不撑爆上下文。

#### 支柱 3：写后自动验证与精准自愈闭环
- **即时语法守门**：`edit_file` 与 `write_file` 在写入 `.py` / `.json` 后立即运行零依赖语法解析（`ast.parse` / `json.loads`），若出现语法错误，直接把行号与错误信息附在本次工具返回值里（`⚠ 语法检查未通过：line X: ...`），引导模型下一轮秒修，无需额外调一次 `shell`。
- **简化无效微启发式**：保留高信噪比守门（连续 3 次完全相同参数失败硬锁、路径存在性校验、结构化 Pydantic 参数纠偏），清理过度干预的碎片化软提示与误伤型正则拦截，让模型把注意力集中在真实工具输出（exit code、stderr、diff、测试结果）上。

#### 支柱 4：上下文工程与前缀缓存最大化
- **严格稳定前缀**：`msgs[0]`（系统提示 + 日期/模型/工作区事实）+ 技能目录 + MCP 工具组目录 + 精简核心工具 Schema 保持逐字节稳定，最大化 Prompt Cache 命中率（目标同会话多轮 ≥80%）。
- **结构化上下文压缩**：触发压缩时自动保留「当前工作目录 + 本会话读/改过的关键文件路径列表 + 用户约束 + 最近 6 轮完整交互」，避免长任务中段遗忘刚改过的文件与目标。
- **继续强化自动程序复用**：保持零配置全自动沉淀、`Read→Write` 动态 `llm_call` 合成与语义召回，并确保新核心原语（`read_file` / `edit_file` / `write_file` / `grep` / `shell`）完整纳入路径提取与参数化规则。

---

### 4.3 前端精简架构（目标：30.0k → ≤15k 行）

#### 保留的界面与交互（保持原视觉风格不变）
- 左侧会话栏（新建、搜索、批量管理、置顶/重命名/标签/删除 `···` 菜单，**移除「智能体协作」分区**）
- 主聊天区（空态大输入框 + `对话 / 执行` 切换，**移除「任务模式」按钮与 `TaskChatBridge`**；虚拟滚动消息流、Markdown/代码/HTML App 预览、图片灯箱、审批卡片、执行轨迹图、消息编辑/重发/复制/赞踩）
- 右侧「本轮任务」抽屉（`ExecutionPanel`：执行记录 / 产物预览下载 / 自动复用程序）
- 独立「产物库」全屏视图（`ArtifactsView`）
- `Ctrl+K` 命令面板（清理已删设置页与死视图项）、工作目录选择器（`DirPicker`）、快捷键帮助

#### 设置弹窗收敛：10 组 27 面板 → **4 个核心面板**
1. **模型**（`ModelPane`：模型列表 + 连接管理）
2. **MCP 与技能**（`AbilityPane`：MCP 服务器接入与工具组状态 + 精简后的 `SkillsPane` 子页签，**[设计拍板]**：删除 1,182 行 `skillsPresets.ts`，保留轻量本地 `SKILL.md` 查看/编辑管理，不额外占一级设置 tab）
3. **记忆**（`MemoriesPane`：长期记忆管理与摘要）
4. **系统与日志**（合并 `GeneralPane` 核心参数/工作目录/HITL 审批/文件快照 + `RuntimeLogsPane` 实时日志与健康概览；保留顶栏 `运行日志 (Ctrl+\`)` 直达）

> 整块删除的前端文件：
> - `components/collab-v2/`（7 文件）、`hooks/useCollabV2.ts`、`lib/collabV2Api.ts`、`lib/collabView.ts`、`store/collab.ts`
> - `components/chat/TaskChatBridge.tsx`、`components/settings/Task*.tsx`（9 文件）、`components/settings/TasksPane.tsx`、`components/settings/AutomationPane.tsx`、`lib/task*.ts`（7 文件）、`styles/task-*.css`（3 文件）
> - `components/settings/{A2a,Orchestration,Workers,Rag,Eval,Replays,Plugins,ApiKeys,LocalLlm}Pane.tsx`、`components/settings/skillsPresets.ts`、`components/WorkerModal.tsx`、`components/message/A2aDelegationBlock.tsx`、`types/a2a.ts`
> - 清理 `store/ui.ts` 中死状态（`tasksOpen`、`taskFocusId`、`taskDraft`、`canvasOpen`、`studioOpen`、`collabOpen`、`bottomLogOpen`）

#### CSS 清理与瘦身（7,052 → ≤2,500 行）
- 删除 `task-center.css`、`task-messages.css`、`task-workspace.css`、`collab-v2.css`。
- 清理 `extra.css`（4,755 行）、`style.css`（1,018 行）、`ui-polish.css`（514 行）中所有属于已删模块（协作、任务中心、RAG、评估、回放、A2A、工作流画布、旧版右侧栏等）的死选择器与重复覆盖规则，保持现有浅色/深色主题视觉完全一致。

---

## 5. 分阶段里程碑与验收标准

为保证每一步可独立验证、随时可回滚，实施拆分为 4 个清晰里程碑：

1. **M1 — 后端整块减法（净减 ~2.5 万行）**：
   - 移除 81 个根 shim + 更新内部 import；
   - 移除 `collaboration_v2` / `orchestration` / `a2a` / `workers` / `durable_execution` / `automations` / `rag` / `eval` / `performance` / `plugins` / `replays` / `local_llm` / `tools_extra` / 多租户安全模块 / 冗余 infra；
   - 清理对应 `fastapi_server.py` 路由、`bootstrap.py` 初始化与已删模块的旧测试。
   - **验收**：服务正常启动，`pytest` 全部存活核心测试 100% 通过。
2. **M2 — 前端精简与 CSS 瘦身（净减 ~1.5 万行）**：
   - 删除对应前端组件、store、lib、API 封装与 4 份废弃 CSS；
   - 设置弹窗收拢为 4 个核心面板；清理 `extra.css` 死样式并保持视觉与交互回归零破坏。
   - **验收**：`tsc --noEmit` + `vite build` + 存活前端单测 100% 通过 + 浏览器实测核心路径零报错。
3. **M3 — Agent 核心原语与 MCP 按需发现（能力核心跃升）**：
   - 修复 `code.py` 工作目录解析与 ripgrep 屏蔽 bug；
   - 收敛并升级 12 个核心原语（统一 `read_file`、原子多块 `edit_file` + unified diff + 即时语法校验、统一 `shell` + 大输出落盘、`grep`/`glob`、单一轻量隔离 `subagent`、MCP 按需 `activate_tools`）；
   - 保留历史工具名薄别名兼容已有 `programs/*.json`。
   - **验收**：新增核心原语与 MCP 按需激活自动化测试全部通过；实测默认单轮发送给 LLM 的工具数从 120+ 降至 ≤15。
4. **M4 — 直通推理引擎、并行执行与端到端实测**：
   - 移除默认首轮强制 `planner_node` 往返与冗余 `deps` 字典中转；
   - 实现只读批次 `asyncio.gather` 并发执行 + 结构化上下文压缩；
   - 跑全套后端 pytest + 前端测试 + 实机任务与 2 步自动程序复用验收，核对最终总代码行数（目标 ≤42,000 行，净减 ≥50%）。

---

## 6. 留给实施者的裁量边界（Left to the Builder）

以下细节无需提前锁定，由实施计划与编码阶段按代码实况决定：
- `tools_builtin` 内部拆分文件名与 helper 函数签名；
- `subagent` 内部执行预算默认值（如默认最大步数 15、单批最大并发 4）；
- CSS 清理时按模块逐步删除还是整理为 2–3 个清晰文件（只要保留现有浅/深色视觉且无样式回归）；
- 轻量 `SA_API_TOKEN` 校验的具体实现方式与本机回环放行策略；
- 每个里程碑内部的细粒度提交拆分。
