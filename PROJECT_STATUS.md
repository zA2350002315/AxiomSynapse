# AxiomSynapse 项目实现报告

> 统计基准：2026-09-12 ｜ 代码口径：`app/`（后端）与 `frontend/src/`（前端）实测
> 规模：后端 155 个 Python 文件 / 35,745 行；前端 94 个 ts·tsx / 18,550 行；141 个 `/api` 路由映射

---

## 一、定位与技术栈

- **定位**：纯异步 Agent 引擎 + Web 控制台（"Synapse 控制台"），交互参考 OpenAI Codex，支持对话/执行双模式、本地与云端模型并存。
- **后端**：原生 **FastAPI + uvicorn**；自建状态图运行时（`graph_runtime`，LangGraph 式节点/条件边）；**litellm** 统一模型接入；支持 **MCP**、**A2A** 协议。
- **前端**：React 18 + Vite + TypeScript + zustand，构建产物输出到 `web/` 由后端同源托管。
- **响应规范**：统一信封 `{ok, data}`，SSE 流式输出。

## 二、核心 Agent 运行时（`app/graph_runtime`）

- **五类核心节点**：`planner_node → llm_node → tool_node → verify_node → final_node`，图由节点清单数据驱动装配，支持动态工具节点与 HITL 人工审批节点。
- **守卫机制**：循环守卫 `loop_guard`、路径守卫 `path_guard`、命令熔断 `cmd_circuit`、上下文管理 `context`、worker 图 `worker_graph`、程序桥 `program_bridge`。
- **统一质量门（`quality_gate`）**：拒答 / 事实证据 / 计划未完成 / 引用 / 不可信复述 / 原始工具回显，合并检查、合并 nudge、共享重试预算。
- **Ask / Code 双模式**：
  - Ask（对话）：清空工具 schema，零工具、零文件副作用，质量门直接放行；
  - Code（执行）：完整工具链与审批流程。
- **运行预算**：最大 120 步、上下文上限 200,000 token、工具锁分级（medium）。

## 三、工具体系（25 个常驻内建 + 动态扩展）

| 类别 | 工具 |
| --- | --- |
| 文件 / 代码 | read_file、read_file_lines、write_file、edit_file、delete_file、move_file、create_directory、glob_files、grep_code |
| 命令执行 | code_exec、powershell |
| 网络 | http_get、http_post、web_fetch |
| 数据库 | db_query、db_execute |
| 图像 | image_gen、list_image_backends（对接 ComfyUI） |
| 任务 / 自动化 / 记忆 | task_*、automation_create/list/delete/toggle、memory_tidy、parallel_delegate、read_tool_output |

- **动态扩展**：技能系统（`skills_lib`，查找/加载/运行技能脚本）、MCP Server、A2A 跨智能体委派、`program` 可视化程序编排。

## 四、模型接入（`models.json` + `llm_registry` / `local_llm`）

- **4 个 Provider**：本地 llama-server（18080）、DeepSeek、火山方舟 Ark、本地 ComfyUI。
- **8 个模型条目**，当前默认模型为本地 `Qwen3.8-27B`。
- **本地 llama.cpp 接入**：加载 GGUF、全 GPU offload、KV 缓存 q8_0、前缀缓存命中遥测；提供启动/停止/下载/进度/增删模型 API。
- 支持模型自动发现（discover）与连通性测试（test）。

## 五、RAG 与记忆

- **RAG（`app/rag`）**：文档管理、分块（chunker）、混合检索（hybrid）、重排（reranker）、向量库、上传/重建索引。
- **长期记忆（`memory_store`）**：场景归集、记忆简报 brief（可重生成）、记忆图谱、记忆链接/撤回/恢复/综合。

## 六、协作、编排与持久执行

- **A2A**：注册表、收件箱、委派存储、server/client（`a2a_*`、`api_a2a`、`mcp_a2a_server`）。
- **collaboration_v2**：多智能体房间、消息总线、Agent 名册、语音调度、群组消息。
- **orchestration**：角色 Agent、编排器、运行模式与历史。
- **durable_execution**：持久化任务、任务管理器、故障恢复（recover）。

## 七、安全（`app/security`）

- API Key 全生命周期管理（创建/轮换/更新/吊销）；RBAC 权限；审计日志（可清理）；内容安全；提示注入防护（`injection.py`）；工具沙箱（`sandbox.py`）。

## 八、可观测性、评估与性能

- **可观测**：结构化日志、日志环（log_ring）、metrics、tracing、错误分类与错误码、运行时日志面板。
- **评估（`app/eval`）**：数据集、运行器、评分器、评估报告。
- **性能（`app/performance`）**：LRU 缓存、连接池、批处理、请求合并。
- **插件（`app/plugins`）**：清单、管理器（安装/启停/更新/卸载）、沙箱。

## 九、前端控制台（Codex 风格）

- **空态居中任务编排器（EmptyState）**：大输入框自适应高度、Enter 发送 / Shift+Enter 换行、模型与工作目录胶囊、Ask/Code 切换；空会话时隐藏底部输入框，保证单一入口。
- **会话任务队列（SessionItem）**：标题 + 条数/成本/模型，右侧状态胶囊（执行中/完成/已停止/待开始），重命名/置顶/删除/标签操作保留。
- **消息渲染**：Markdown / MarkdownHeavy、思考块、计划卡、审批卡、执行时间线、A2A 委派块、消息操作（复制/赞踩/重生成/删除）。
- **右侧三面板**：
  - FlowPanel：时间线 / 耗时瀑布、类型筛选、统计仪表盘、**Codex 可折叠工作块**（已完成自动成组折叠、运行块自动展开）；
  - ProgramsPanel：程序注册表与自动路由；
  - InboxPanel：收件箱。
- **产物系统**：ArtifactsPanel / ArtifactsView、AppRenderer（已修复刷新黑屏）、产物库分类。
- **22 个设置面板**（模型、本地模型、API Key、RAG、记忆、技能、插件、编排、自动化、评估、回放、任务、Worker、日志等）。
- **全局能力**：命令面板、斜杠菜单、模型选择器、Toast、主题切换、错误边界、WebSocket 实时、连接弹窗、目录选择器。

## 十、持久化与数据落盘

- **SQLite**：artifacts、durable_tasks、memory、task、ledger、transcripts、checkpoint。
- **目录**：`chat_history.d`（会话线程）、`rag_docs`、`replays`、`collab_v2`、`plugins`、`logs`、上传与附件目录。

## 十一、本主线近期完成项

1. 后端整体迁移为**原生 FastAPI**（统一响应信封、路由表集中注册）。
2. **llama.cpp（llama-server）**接入本地 27B GGUF，前端可选为当前模型。
3. **Codex 批次 1**：居中空态编排器 + 左侧任务队列。
4. **Ask / Code 真实功能化**（贯通前后端，非仅 UI），并经端到端实测。
5. **Codex 批次 2**：执行面板可折叠工作块。
6. 修复前端动画产物刷新后黑屏；统一缓存命中率口径（Σ命中 token / Σ输入 token）。

## 十二、待办与已知限制

- **批次 3**（抽公共状态组件、统一各面板视觉）尚未开始。
- 全部改动**尚未 git commit**。
- FlowPanel 仅展示当前**实时** trace，切换到历史会话不回放历史执行链路（当前设计）。
- 云端 API 模式与本地模式相互独立，默认模式可由前端自选。


## 十三、生产收尾进展（2026-09-13）

1. **依赖锁定**：新增 `requirements-lock.txt`（161 个精确 `==` 版本），原 `requirements.txt`（`>=`）保留作为宽松声明。
2. **版本管理**：两次提交落地，轻量 tag `v0.9.0-beta`；提交链 ae547e2 → 3c55247 → a41ff0c。
3. **测试分层（关键）**：`pytest.ini` 默认 `addopts = -m "not e2e"`：
   - **离线/快速套件（默认）**：814 过 / 2 跳过 / 57s，纯单测、无需后端、不耗 API 额度；
   - **live 套件**：`pytest -m e2e`（126 项，需启动后端 + 真实 LLM），覆盖 e2e / 多轮 / 稳定性 / 浸泡。
4. **顺带修复的生产健壮性问题**：
   - `quality_gate` / `tools_builtin` 对 `plan / tools_used / tool_calls_log / messages` 全部 getattr 兜底，避免缺属性 AttributeError；
   - `mcp_servers.load_env` 跳过 `.env` 空占位，不再用空值覆盖真实环境凭据；
   - 清理已被 `state.history_summary` 取代的死代码（`_is_frozen_summary` / `_FROZEN_PREFIX`）与 3 个过时测试。
5. **生产就绪度评估**：单机 / 内网自用约 85%（beta+，可日常使用）；对外多用户 SaaS 约 40–50%，仍缺认证授权、多租户、无状态化与 CI 全绿。

### 仍待处理
- live 多轮（test_multi_turn）真实 LLM 用例的稳定性 triage（慢、个别 ReadTimeout，偏 flaky）；
- 是否清理 `data/checkpoint.db` 历史测试残留行（删数据，高风险，需用户确认）；
- 对外 SaaS 化：认证授权 / 多租户 / 无状态部署 / CI 流水线。


## 十四、防卡死安全网补齐（2026-09-13 续）

在离线套件全绿基础上，针对 live 多轮暴露的"智能体一直跑到客户端超时"补齐两道生产级防线：

1. **并行空产出计数修复（e6552a5）**：并行工具批次中各分支从同一过期基线各自 +1、合并走后写覆盖，使 `_empty_yield_streak` 永远停在 1、无法触发强制收尾。改为合并时跳过该计数、批次结束后统一重算（批次内有非空进展则清零，否则累加空产出分支数），达 `max_empty_yields` 即强制收尾。新增离线回归 `test_parallel_empty_yields_accumulate`。
2. **MCP 失败等待缩短（88810c2）**：单次调用超时硬下限 30s→15s（原下限为 ComfyUI 慢工具准备，却让秒回的 Tavily 卡死时多等一倍）；Tavily 显式 timeout=15，单次失败从约 35s 降到约 15s，慢工具仍可用各自高超时（ComfyUI=300）。
3. **单轮协作式墙钟上限（4918aad）**：`SynapseState.deadline_ts`，图主循环在节点之间检查（不打断正在执行的工具/写入），到点复用步数熔断路径返回已有进展。默认 200s（`SA_RUN_WALL_LIMIT` 可调），先于非流式客户端 240s；收尾消息区分"时间上限/步数上限"。新增离线回归 `test_wall_deadline_graceful_wrap`。

### 防卡死防线全景
步数上限 max_steps → 空产出连续计数（含并行）→ 异常/循环守卫（weak/medium/strict）→ **墙钟上限 deadline_ts** → 用户"停止"按钮；生产前端默认走 SSE 流式，长任务增量可见、不存在非流式单次读超时。

### 现状口径
- 离线默认套件：**816 过 / 2 跳过 / 57s**（开发兜底，无需后端/不耗额度）；
- live 套件：`pytest -m e2e`；多轮 19 项中 16 项稳定通过，剩余多步研究类属真实云端模型时延/效率敏感、偏 flaky，墙钟上限保证其必定有界返回而非挂死；
- 提交链：4918aad → 88810c2 → e6552a5 → ae547e2 → 3c55247 → a41ff0c，tag `v0.9.0-beta`。
