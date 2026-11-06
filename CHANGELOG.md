# Changelog

All notable changes to AxiomSynapse will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [Unreleased] - 2026-11-06

### Fixed
- 聊天索引缺失时从已有消息文件重建，避免重启后历史列表为空。
- 协作完整消息保存在历史快照中，仅在成功保存后缩减内存窗口；重连及分页读取包含早期消息。
- 恢复记录保存并校验所有者；无归属的旧记录保留给本地管理员处理。
- 搜索缺少依赖、密钥及服务失败时返回明确失败状态，不再计为工具成功。
- Windows 启动器核实进程归属后才停止服务，拒绝关闭占用端口的其他程序。
- 前端构建保留旧版资源，避免已打开页面的延迟加载失效。旧资源仅在停机且旧客户端退出后清理。

## [Unreleased] - 2026-09-08

### 里程碑：P3-3 统一 HTTP 层完成 + 全量接口测试 + E2E 测试

### Added
- **全量接口测试脚本**：`scripts/test_all_apis.py`，覆盖 66 个接口（GET/POST/DELETE），自动校验返回字段，输出 JSON 报告
- **核心聊天流程 E2E 测试**：`tests/e2e_chat_flow.py`，7 个测试覆盖完整用户流程（健康检查→模型列表→创建会话→发送消息→会话列表→删除会话→设置往返），11 秒完成
- **日志环独立模块**：`app/log_ring.py`，从 server.py 拆分出 170 行日志环代码
- **全局状态初始化模块**：`app/bootstrap.py`，从 server.py 拆分出 450 行全局状态、工具函数、_Services 类
- **标准库 HTTP 服务器模块**：`app/legacy_server.py`，从 server.py 拆分出 998 行 Handler 类、路由表、QuietServer 类（DEPRECATED，仅作参考保留）

### Fixed
- **`/api/eval/run` 500 错误**：`EvalDataset` 对象无 `samples` 属性（改用 `list_samples(limit=)`）+ 缺少 `json` 导入
- **`/api/eval/datasets` (POST) 500 错误**：缺少 `json` 导入，`json.dumps` 报 NameError
- **`/api/schema/validate` (POST) 500 错误**：`ValidationError` 对象不能被 JSON 序列化，转换为 `{"field", "message"}` 字典

### Changed
- **P3-3 统一 HTTP 层完成**：删除 `app/server.py`（原 1523 行），`app/fastapi_server.py` 成为唯一 HTTP 入口
  - 全局状态初始化移到 `app/bootstrap.py`（`bootstrap.init()` 在 fastapi_server 启动时调用）
  - 标准库 HTTP 实现移到 `app/legacy_server.py`（标记为 DEPRECATED）
  - 日志环移到 `app/log_ring.py`
  - 所有模块的导入已更新（`from app.server import` → `from app.bootstrap import` / `from app.legacy_server import`）
- **后端启动命令**：`python -m app.server` → `python -m app.fastapi_server`
- **接口响应格式**：全部统一为 `{ok: true, request_id: "...", data: {...}}`，前端 `api.ts` 已自动解包，零改动

### 测试验证
- **全量接口测试**：66 个接口，64 个通过（97%），2 个失败为测试数据重复（正常校验）
- **核心聊天流程 E2E**：7 个测试全部通过，运行时间 11.21 秒
- **无迁移引入的接口故障**：所有接口 URL、请求体、响应格式保持不变

## [Unreleased] - 2026-09-07

### 里程碑：FastAPI 迁移 + WebSocket 实时总线 + 前端深度优化

### Added
- **FastAPI 迁移**：`app/fastapi_server.py` + `app/fastapi_adapter.py`，原有 handler 零改动接入 FastAPI
  - 通用适配器包装 `def handle_xxx(h, body)` 签名，自动获得 OpenAPI 文档 / CORS / GZip / 异常处理 / Depends 鉴权
  - lifespan 替代 deprecated on_event；请求计时中间件（X-Response-Time + >2s [slow] 日志）
  - 统一 404/500 异常处理器，不暴露堆栈
- **WebSocket 实时事件总线**：`app/ws_manager.py` + `frontend/src/lib/ws.ts`
  - EventBus 线程安全 + 主题订阅（logs/hitl/agent/sessions/settings/custom）
  - 自动重连指数退避 + 30s 心跳 + 多标签页同步
  - 后端 4 个推送钩子：日志广播 / HITL 待审批 / agent 成功失败 / 会话变更
- **运行健康面板**：`GET /api/health` 聚合统计 + 前端双 Tab
  - 概览：服务状态 / 运行时长 / 当前模型 / 日志级别分布 / 最近错误 / 慢请求 Top / 工具失败率 / 缓存命中率
  - 原始日志：级别过滤 / 关键词搜索 / 暂停恢复 / 自动滚动 / 导出
- **可交互网页生成**：系统提示词引导模型用 ```app 代码块输出完整 HTML
  - 前端 AppRenderer sandbox iframe 渲染（allow-scripts，隔离安全）
  - 支持刷新 / 查看源码 / 新标签页打开
- **工具步骤内嵌对话**：`frontend/src/components/message/ToolSteps.tsx`
  - 每条 assistant 消息下方展示工具调用卡片（序号/状态/工具名/耗时/参数预览）
  - 点击展开完整参数 JSON；最新消息从 trace store 补全 args/error
- **前端性能优化**：
  - Markdown 懒加载（158KB react-markdown 按需加载，流式期间渲染纯文本）
  - TracePanel 懒加载（默认隐藏时不下载）
  - 代码块复制按钮（悬停显示，1.5s 已复制反馈）
  - 全局快捷键：Ctrl+, 打开设置 / Esc 关弹窗
- **GLM-5.3 Flash 默认模型**：models.json 添加 `ark/glm-5.3-flash` 并设为 default_model

### Fixed
- **聊天空回复**：`console.ts` `result.reply ?? flushText` -> `result.reply || flushText`
- **final_node 跨轮回溯**：遍历时遇 user 即 break，只在当前轮内找 assistant 文本
- **熔断 NameError**：`cmd_circuit.py` `CMD_CIRCUIT_FAILS` 未定义 -> 改用 `fails_threshold`
- **熔断阈值放宽**：窗口 6/失败 4 -> 窗口 10/失败 6
- **CoT 标签兼容**：`CoTProcessor` 正则支持 `<think>` 标签
- **MCP sequential-thinking**：路径修正 + npm 安装
- **MCP comfyui**：新装 comfy-mcp + comfy-cli

### Changed
- **默认模型**：`ark/ark-code-latest` -> `ark/glm-5.3-flash`
- **TracePanel**：移除运行日志 tab（与设置面板重复）
- **暗色模式**：补齐兼容变量映射 + 暗色覆盖 + 微动效
- **设置面板**：统一样式

### 里程碑：P0-P3 全栈优化完成（16 项）

本次提交包含后端优化清单 P0-P3 全部 16 项的实施，以及前端重构、API 统一、新模块集成等重大变更。

### Added

#### P0：地基（代码质量与可维护性）
- **P0-1 超大文件拆分**：`agent_engine.py`（2400+行）和 `graph_runtime.py`（2400+行）拆分为模块包
  - `app/agent_engine/`：`__init__.py`（ToolAgent 组装）、`nodes.py`、`routers.py`、`prompts.py`、`loop_guard.py`、`artifacts.py`、`tools_mixin.py`、`program_mixin.py`、`memory_mixin.py`
  - `app/graph_runtime/`：`__init__.py`（build_graph 入口）、`nodes.py`、`routers.py`、`path_guard.py`、`program_bridge.py`、`artifacts.py`
  - `app/tools_builtin/`：拆分为多个子模块
  - 每个文件 ≤ 400 行，节点函数可独立 import 和测试
- **P0-2 节点闭包解耦**：graph_runtime 节点函数不再闭包引用 agent，改为 `NodeContext` dataclass 显式参数注入
- **P0-3 配置统一**：`app/config.py` 用 pydantic BaseSettings 统一管理 graph_spec/llm_config/tool_config/hitl_config/memory_config，18 个环境变量全部迁移
- **P0-4 核心路径单元测试**：新增 35+ 测试，覆盖图引擎、LLM 适配、工具系统、节点函数

#### P1：架构（能力扩展）
- **P1-1 多智能体编排原语**：`app/orchestration/`
  - 5 种模式：Sequential / Parallel / Debate / Vote / Hierarchical
  - 5 个预置角色：researcher / coder / critic / planner / executor
  - `clone_agent_for_role` 工厂函数：共享核心资源但隔离状态
  - 编排历史 SQLite 持久化
- **P1-2 RAG 流水线**：`app/rag/`
  - 4 种分块策略：固定长度 / 语义 / 递归 / Markdown 感知
  - 3 种向量存储：Memory / Chroma / Qdrant
  - 3 种重排序：交叉编码器 / LLM 重排 / 无
  - BM25 混合检索
  - 文档管理器：文件上传（PDF/DOCX/TXT/MD）、列表、详情、删除、重新向量化
- **P1-3 生产部署套件**：`deploy/`
  - Dockerfile（多阶段构建、非 root 用户、健康检查）
  - docker-compose.yml（app + redis + 向量库 + otel-collector）
  - K8s Helm chart（deployment/service/configmap/secret/hpa/pdb）
  - `app/health.py`：/healthz、/readyz
  - `app/metrics.py`：Prometheus 指标
  - `app/graceful_shutdown.py`：优雅停机
- **P1-4 错误处理与可恢复性**：`app/errors.py`
  - 错误分类：TransientError / PermanentError / StateError
  - 统一错误响应格式：`{error_code, message, retryable, details}`

#### P2：产品化（质量与体验）
- **P2-1 评估框架**：`app/eval/`
  - 数据集管理（JSONL 格式、版本化）
  - 评估运行器、指标（准确率/工具调用成功率/步数/成本/延迟）
  - 评分器（规则/LLM/人工）、报告生成
- **P2-2 文档与示例**：`docs/` + `examples/`
  - quickstart.md、architecture.md、how-to/、api/
  - 4 个可运行示例：简单对话 / 工具调用 / 多智能体 / RAG
- **P2-3 预构建工具集**：`app/tools_extra/`
  - 5 工具组共 28 函数：web / database / email / calendar / file / git / api
- **P2-4 可观测性增强**：
  - `app/tracing.py`：分布式追踪
  - `app/structured_logging.py`：JSON 格式日志
  - `app/session_replay.py`：会话回放

#### P3：进阶（前沿与优化）
- **P3-1 性能优化**：`app/performance/`
  - BatchProcessor（批量推理）、ConnectionPool（连接池）、LRUCache、RequestMerger（请求合并）
- **P3-2 安全与合规**：`app/security/`
  - RBAC、API Key 管理、内容安全、审计日志
- **P3-3 插件市场与生态**：`app/plugins/`
  - 插件 manifest 标准、插件管理器、沙箱执行
  - 预装 2 个示例插件：hello-world、time-tools
- **P3-4 类型安全与 Schema 演化**：`app/schema/`

#### 新增模块
- **Durable Execution**：`app/durable_execution/`
  - 长任务持久化 + 崩溃恢复 + 检查点
  - 11 个 API 接口
- **统一集成模块**：`app/integration.py`
  - 默认启用全部集成，移除环境变量开关
- **启动脚本**：`start_with_integrations.py`

### Changed

#### API 统一
- 所有接口统一响应格式：
  - 成功：`{ok: true, request_id, data}`
  - 错误：`{ok: false, error, error_code, message, request_id}`
- 批量替换 151 处错误响应 + 132 处成功响应
- 新增 24 个新接口（RAG、编排、可观测性、评估、性能、安全、Schema、错误、插件管理）

#### 前端重构
- 组件拆分：`chat/`、`message/`、`input/`、`sidebar/` 子目录
- 新增设置面板：ApiKeysPane、EvalPane、OrchestrationPane、PluginsPane、RagPane、ReplaysPane、UsagePane
- 新增组件：AppRenderer、CommandPalette、MessageList
- 适配新的统一响应格式

#### 性能优化
- LLM 超时：60s → 180s（`SA_LLM_TIMEOUT` 可配置）
- LLM 重试次数：3 → 2
- 工具按需加载：默认只注入核心工具组，其他通过 `enable_tool_group` 按需激活
- 同步 I/O 异步化：`ledger._write` 改用 `asyncio.to_thread`
- MCP 工具常驻 + 工具结果缓存（LRU + TTL 300s + 容量 400）
- 程序编译走流式 `stream_chat`
- analyze 节点上下文瘦身（上游产出截断 6000 字符 + 历史 tool 消息丢弃）

#### 工具系统
- `ToolSpec` 添加 `priority` 字段（机制保留，默认全部为 0，按字母排序）
- SLOW_TOOL_HINT 从硬过滤改为"可见但警告"模式
- TOOL_USAGE_HINT 追加使用提示到工具描述
- 无损兜底：模型请求未激活工具时自动激活组

#### 系统提示词
- 更新为 V3（v3·2026-09-07）
- 借鉴 Claude Code 设计
- 新增 6 项能力说明（RAG/多智能体编排/持久化任务/程序物化/预构建工具集/插件系统）
- 新增 3 条执行纪律（不做多余的事、验证文化、工具结果摘要）
- 新增元思考压缩规则
- 工具选择原则：根据任务场景自己判断，不设固定优先级

#### 请求幂等性
- `_REQUEST_CACHE`：按 `thread_id` 分组，LRU 淘汰（每线程最多 32 条）
- 请求 ID：优先用 `message_id`，否则用 `user_msg` 的 MD5 hash
- 非流式和流式请求都支持幂等性
- 重复请求直接返回缓存结果（0ms）

#### 续跑提示隔离
- `_block_resume` 只在用户明确说"继续/接着/续跑/下一步/continue/resume"时才注入续跑提示
- 去掉了相关性判断（relevance 基于 CJK 2-gram，太宽松）

#### 技能加载缓存
- `load_skill` 和 `read_skill_file` 添加全局缓存
- 避免重复读取文件和解析

### Fixed

- 408 超时：引擎写死 60 秒超时，litellm 客户端超时自标 status_code=408
- 多智能体编排 bug：`create_role_agent` 没传 agent 实例，改为 `clone_agent_for_role`
- RAG 上传失败：Python 3.13 移除 cgi 模块，重写 `_parse_multipart` 手动解析
- 前缀路由 404：`_POST_ALLOWED` 只允许固定前缀，改为动态检查所有 `_POST_PREFIX`
- `program_mixin.py` 重复导入 build_graph
- `producer.py` 运行失败模式判断不完整（缺"工具"前缀）
- SSE 异常分支中 `_sse_fut` 未设置 result/exception，导致等待的重复请求永远挂起

### Removed

- 删除 8 个废弃老接口（前端完全未使用）
- 旧插件系统 `app/plugin_lib.py` 保留（前端仍在使用 /api/plugins，与新插件系统并存）
- 删除临时文件 24 个、缓存目录 2 个、无用目录 7 个、无关文档 17 个、临时脚本/测试 4 个、过时 JSON 5 个
- 删除旧的超大文件：`app/agent_engine.py`、`app/graph_runtime.py`、`app/tools_builtin.py`

### Security

- 内容安全：PII 检测、敏感词过滤
- API Key 管理：创建/删除/轮换/更新
- 审计日志：所有操作不可篡改审计日志
- RBAC 权限控制框架

### Performance

- 程序模式 token 消耗：loop 基线 17.4k tok/次 → 程序 5.2k tok/次（-70%）
- 工具注入：默认只注入核心组（~40 个），不再每次发 159 个
- 请求幂等性：重复请求 0ms 返回
- 技能加载：全局缓存，避免重复文件 I/O

---

## [0.1.0] - 2026-08-23

### Added
- 初始版本：状态-突触（State-Synapse）图驱动多智能体 AI 应用平台
- 四层架构：内核引擎 / 工具与接口抽象 / 功能节点 / 持久化适配器
- 程序物化新范式：复杂重复任务编译为带验收门的确定性程序
- A2A 原生支持：多智能体协作与子代理委派
- MCP 工具总线：stdio + Streamable HTTP 双传输
- 长期记忆库：多层记忆架构
- Web 控制台：React + SSE 流式
