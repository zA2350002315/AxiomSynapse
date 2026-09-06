# SynapseAgent (synapse-agent)

**每个重复任务，编译成带验收门的确定性程序。**

> 📋 [变更日志 CHANGELOG.md](./CHANGELOG.md) | 📚 [文档目录](./docs/README.md) | 🚀 [快速开始](./docs/quickstart.md)

实测（生产任务 memory-tidy，每日 04:00 automation，模型 ark/glm-5.3-flash）：loop 基线 **17.4k tok/次** → 程序 **5.2k tok/次**（**-70%**，方差 ±2.4%），交叉点第 1 次执行。

![判决实验：程序 vs loop 累计成本摊销曲线](docs/judgment_curve.svg)

> 复现：`python scripts/judgment_experiment.py --baseline 2 --runs 5` · 全量 631 用例零真实 LLM/key（625 通过 + 4 按需 skip，2 条历史基线失败待修）
>
> 对照系：AWM（CMU）/ ReasoningBank（Google）把轨迹经验蒸馏为**提示注入式**策略记忆——本项目把同样的经验编译为**带验收门的可执行程序**：不止注入，还能验收（pass^N）、能对账（账本摊销）、能证伪（fail-closed 注册）。

---

生产级、工程解耦、**纯异步**、自研内核的「状态-突触（State-Synapse）」图驱动多智能体 AI 应用平台（核心框架 `synapse_agent/` + 应用层 `app/`）。

- **极简依赖**：运行时核心依赖仅 `pydantic>=2.0` + `mcp>=2`（官方 MCP SDK 2.x），LLM 传输内核为 **LiteLLM**（OpenAI 兼容 / Anthropic 双协议，统一重试与协议归一），核心为 `synapse_agent/` 分层包，各模块可独立复用
- **四层解耦**：内核引擎 / 工具与接口抽象 / 功能节点 / 持久化适配器，层间只通过接口与 State 通信
- **多模型路由**：`LLMRouter` 按模型名分发到 `BaseLLMAdapter` 实现；`models.json` 以 **provider 为头等概念**声明模型池（provider 定义 base_url 与 env_key；生效文件含本地 key，已 `.gitignore` 不入库，模板见 `models.json.example`），适配器按 provider 构建并即时重注册
- **工具自描述**：`@tool` 由函数类型注解 + Docstring 自动提取 OpenAPI/JSON Schema
- **自愈闭环**：思考流隔离（CoT）、JSON 语法/参数校验错误自动跳转 Fixer 纠错重试
- **认知两件套**：规划（Plan-and-Execute）/ 记忆（记忆即决策）
- **长期记忆库**：多层记忆架构——重要性评分 + **时间衰减**（`score × 0.5^(idle/30d)`）、**纠错生命周期**（retract/reinstate/supersede）、**记忆图谱**（无向双链 + Dice 共现自动建链 + 定期 consolidate）、情绪标注，检索时邻接记忆一并注入
- **安全内置**：HITL 审批、输入通道分离（`<untrusted_data>` 注入防护 + 复述泄露门）、一键终止、异常序列检测、只读结果 TTL 缓存
- **Checkpoint**：内存 / SQLite / Redis 状态快照，支持按 thread_id 恢复
- **应用层组装**：`app/` 在核心框架上落地完整 Agent 服务——Web 控制台（React + SSE 流式 / 审批 / 实时轨迹）、MCP 工具总线（stdio + Streamable HTTP 双传输）、A2A mesh 多智能体协作与子代理（sub-agents）委派、**定时任务调度器**（cron 语义守护线程，独立 thread_id 执行）、技能库（`.skills/` SKILL.md 契约加载）、生图（**无写死默认后端**：`image_gen` 内建直调 OpenAI Images 兼容通道 / 本地 ComfyUI，复杂需求由智能体经 comfyui-mcp 自行搭建并运行工作流）、160+ 内置/外部工具
- **多智能体编排**：5 种模式（Sequential/Parallel/Debate/Vote/Hierarchical）+ 5 个预置角色，`clone_agent_for_role` 共享核心资源但隔离状态
- **RAG 知识库**：4 种分块策略 + 3 种向量存储 + BM25 混合检索，支持 PDF/DOCX/TXT/MD 文件上传与管理
- **Durable Execution**：长任务持久化 + 崩溃恢复 + 检查点，后台异步执行不阻塞对话
- **插件系统**：统一 manifest 标准 + 沙箱执行 + 预装示例插件
- **评估框架**：数据集管理 + 多维度指标 + 规则/LLM/人工评分
- **生产部署**：Docker/K8s/Helm + Prometheus 指标 + 优雅停机 + 健康检查
- **请求幂等性**：同一消息重复发送直接返回缓存结果，避免重复执行
- **机制层护城河**：写承诺门（确定性写校验）/ **收尾质量门**（拒绝·事实·计划·引用·泄露 5 类检查合并单道统一守门，共享重试预算，预算用尽打标放行绝不静默）/ `<untrusted_data>` 输入隔离 / 上下文压缩（规划锚定）/ 验证熔断（客观校验失败降级），工程化而非纯提示词

## 安装

```bash
pip install -e .              # 运行时核心依赖：pydantic + mcp
pip install -r requirements.txt   # 完整依赖（含 LiteLLM 传输内核、PDF 导出等）
pip install -e ".[dev]"       # 开发依赖追加 pytest
```

## 四层架构

| 层 | 组件 | 职责 |
| --- | --- | --- |
| **1. 内核引擎** | `SynapseState` / `SynapseGraph` / 异常体系 | 状态模型、节点注册、条件路由、异步主循环、步数熔断、Hooks、节点重试（零业务逻辑，不含任何 LLM 硬编码） |
| **2. 工具与接口抽象** | `ToolRegistry` / `BaseLLMAdapter` / `DeepSeekAdapter` / `LLMRouter` | `@tool` 注册 + JSON Schema 提取 + 异步 safe_call；LLM 调用规范化接口与多模型路由 |
| **3. 功能节点** | `CoTProcessor` / `JSONFixerNode` / `ContextCompressor` | 思考流隔离（`<thought>` → `scratchpad['thinking_logs']`）、格式修复（错误拼回 Prompt 触发重试）、上下文滑动窗口裁剪 |
| **4. 持久化适配器** | `BaseCheckpointSaver` / `MemoryCheckpointSaver` / `SQLiteCheckpointSaver` | 状态快照序列化/读取，内存与 SQLite 双实现 |

## 快速开始

```python
import asyncio
from synapse_agent import ContextCompressor, SynapseGraph, SynapseState

app = SynapseGraph(
    state_schema=SynapseState,
    compressor=ContextCompressor(max_turns=3),   # 进 LLM 节点前自动裁上下文
)

@app.node("llm_reason", compress=True, max_retries=2)
async def reasoning(state: SynapseState) -> SynapseState:
    # ... 调用 LLM，把结果写进 state
    return state

@app.router("llm_reason")
async def route_after_reason(state: SynapseState) -> str:
    if state.final_output:
        return "__END__"
    return "fix_node"   # 识别到错误 → 跳转修复节点

@app.node("fix_node")
async def fix_node(state: SynapseState) -> SynapseState:
    # ... 修正上次输出
    return state

app.set_entry_point("llm_reason")
app.add_edge("fix_node", "llm_reason")

state = asyncio.run(app.run(SynapseState(thread_id="task-1")))
print(state.final_output)
```

## 核心概念

| 概念 | 说明 |
| --- | --- |
| **Node（神经元）** | `@app.node(name)` 注册的异步/同步节点函数：`fn(state) -> state` |
| **Router（突触）** | `@app.router(name)` 注册条件路由：`fn(state) -> 下一节点名 \| None \| "__END__"`，优先级高于静态边 |
| **Edge（静态边）** | `app.add_edge(a, b)` 直接指定 `a -> b` |
| **Hooks** | `@app.on_node_start` / `@app.on_node_end`，注入日志或 Checkpointing |
| **Compressor** | `ContextCompressor(max_turns=N)`，保留 System + 最近 N 轮，其余归档到 `scratchpad['archived_messages']` |
| **State** | Pydantic 模型，`run()` 也接受 `dict` 自动校验 |

## 容错语义

- **防死循环**：每轮执行前检查 `step_count >= max_steps`，触发则抛 `MaxStepsExceededError`（异常携带 `step_count` / `max_steps`）。
- **节点重试**：`@app.node(name, max_retries=k)` 启用指数退避重试（`retry_base_delay * 2^n`，封顶 `retry_max_delay`）。重试耗尽后异常**不向上抛出**，而是写入 `state.error`（格式 `[node] ErrorType: msg`），交由 Router / 安全节点处理；无路由时循环自然结束。
- **节点返回 `None`**：保留原地修改的 state（两种写法均可）。
- **Fail-fast 校验**：重复注册节点 / 路由冲突 / 重复静态边 / 引用未注册节点，均在注册期或路由期抛明确异常。

## 多模型路由与真实 LLM 接入

应用层推荐用 `models.json` 声明模型池（provider 为头等概念，`env_key` 指向环境变量名；本地便捷部署也可直存 key——生效文件含本地 key 已 `.gitignore` 不入库，模板见 `models.json.example`），适配器按 provider `base_url` + 凭据构建，传输统一走 LiteLLM：

```json
{
  "providers": {
    "deepseek": { "name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "env_key": "DEEPSEEK_API_KEY", "wire_api": "chat" },
    "openrouter": { "name": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "env_key": "OPENROUTER_API_KEY", "wire_api": "chat" }
  },
  "models": [
    { "id": "deepseek/deepseek-v4-flash", "label": "DeepSeek V4 Flash", "provider": "deepseek", "model": "deepseek-v4-flash" },
    { "id": "openrouter/nemotron-3-super-120b:free", "label": "Nemotron 3 Super", "provider": "openrouter", "model": "nemotron-3-super-120b:free" }
  ],
  "default_model": "deepseek/deepseek-v4-flash"
}
```

模型 id 一律带 provider 前缀；当前默认模型见本仓 `models.json`（`ark/glm-5.3-flash`，Volcengine Ark Plan 端点）。

框架层亦可直接注册适配器：

```python
from synapse_agent import DeepSeekAdapter, LLMRouter

router = LLMRouter()
router.register("deepseek-v4-flash", DeepSeekAdapter(
    api_key=os.environ["DEEPSEEK_API_KEY"],   # 生产环境用环境变量注入
    model="deepseek-v4-flash",
    base_url="https://api.deepseek.com/v1",
))
result = await router.chat([{"role": "user", "content": "你好"}], model="deepseek-v4-flash")
```

## 完整闭环 Demo

`python examples/demo.py` 演示：用户提问 → LLM 思考 + 生成 Tool Call → 调用失败/参数错误 → 自动跳转 Fixer 纠错 → 重试成功 → 最终回答 → Checkpoint 恢复验证。默认用确定性 ScriptedLLM 保证闭环可复现；切真实 DeepSeek 只需把 `llm` 指向注册的 `deepseek-v4-flash` 模型。

## 真实工具 Agent（app/agent_engine.py + app/server.py）

```bash
python -m app.server   # 起本地代理：http://127.0.0.1:8765
```

- **原生 function calling**：工具 Schema 经 OpenAI 兼容 `tools` 参数注入，
  模型返回结构化 `tool_calls` 直接执行，**全程无文本 JSON 解析**——转义、混合文本、
  花括号误判等问题从源头消失；工具结果以 `role=tool` + `tool_call_id` 回填，由 LLM 自愈或收尾；
- **按需加载（Token 控制）**：工具按 MCP server / 来源分组，`active_groups` 只注入激活组的
  Schema（默认 `["local", "filesystem", "tavily", "context7"]`，comfyui/browser/a2a 等组按需激活）；
  同时提供「**目录常驻 + Schema 按需**」动态发现——system prompt 带轻量工具组目录
  （未激活组标注），模型需要时先调用 `enable_tool_group("comfyui")` 元工具激活，
  下一轮自动注入该组完整 Schema，**不存在"不知道有这个工具"**；`/api/tools` 返回
  每工具的 `source`/`active` 状态；
- **现代文件工具链**：`grep_code`（ripgrep 双引擎）/ `glob_files` / `read_file_lines` / `edit_file` /
  `web_fetch` 补齐检索与精准编辑；**只读结果 TTL 缓存**（30s，写类/执行类/委派/生图排除）降本提速；
- **定时任务（automation）**：`POST /api/automations` 创建一次性/周期任务，`app/scheduler.py`
  守护线程每 20s 扫描到期任务，在独立 thread_id 中执行（执行中不重复触发、单次超时 900s、
  结果写回 `last_status/next_run`），配合前端设置页可视化管理；
- **历史滑窗**：每轮自动裁剪超出窗口的旧消息，且**保证不拆散 assistant(tool_calls)/tool
  配对**（reject/中断残留的孤立调用一并清理，防止下次请求 400）；工具结果默认截断 800 字符；
- **慢工具默认禁用**：`directory_tree` / `search_files` 等递归/全盘类工具默认**不注入**
  tools 参数（模型看不到就不会误调，杜绝大目录扫描卡死会话），system prompt 同步声明；
  MCP 调用默认 20s 超时，传输层故障（子进程崩溃/管道断）连续 2 次自动下线该工具组；
  诊断：`GET /api/trace` 返回最近一次请求的节点级耗时（`SA_TRACE_ECHO=1` 直接打日志）；
- **协议细节**：assistant 消息原样回传 `reasoning_content`（DeepSeek 推理模型要求）、
  历史只保留实际执行的 `tool_calls`（保证与 tool 消息严格配对）；
- 敏感（写类）工具经 `HumanApprovalNode` 挂起，前端审批后 `resume`；
- **收尾质量统一守门**（`graph_runtime._answer_quality_gate`）：模型纯文本收尾时单道门合并检查 5 类问题——无端拒答 / 事实断言无证据（强制走工具或声明来源，杜绝凭记忆编造）/ 计划步骤未完成 / 查了工具却不引用结果 / 复述 `<untrusted_data>` 泄露。合并为一条 nudge 纠正、共享重试预算（2 次），预算用尽按类别打标放行（`_unverified_answer` / `plan_incomplete`）如实标注，绝不静默放水；
- 前端（React SPA，源码 `frontend/`）经 `/api/chat` 走本地代理，**key 只存在服务端**；
  代理不可达时自动降级为本地关键词池（离线演示不中断）。

## 可观测性（GraphTracer）

基于 `on_node_start` / `on_node_end` 钩子的 Trace 组件，不侵入图内核：

```python
from synapse_agent import GraphTracer, OtlpHttpExporter

tracer = GraphTracer(trace_file="trace.jsonl")          # 色彩轨迹 + JSONL 双通道
tracer.attach(app)
state = await app.run(...)
print(tracer.to_json())          # 完整 JSON trace
```

- 事件流：`run_start → (node_start/node_end)* → run_end`，节点事件含 `step`、`duration_ms`、`status`（`error` 时标红）；
- **实时 Token 统计**：业务节点把 `LLMResult.usage` 写入 `scratchpad['last_usage']`，tracer 消费并累计（`run_end.tokens` + `tracer.token_totals(thread_id)`）；
- **工具参数快照**：工具节点写入 `scratchpad['last_tool_call']`（name/args/ok/result），彩色轨迹内联显示 `tool=get_weather({"city":"深圳"}) ✓`；
- **OpenTelemetry 打通**：`exporter=OtlpHttpExporter()`（标准库 urllib 实现 OTLP/HTTP JSON，默认推 `127.0.0.1:4318/v1/traces`），节点合并为 Span（trace_id/span_id/latency/usage/tool 属性）；也可自实现 `BaseSpanExporter`；
- 色彩日志：`▸ start`（黄）/ `✓ done`（绿）/ `✗ done`（红）/ `■ run_end`（紫/红），`color=False` 关闭 ANSI；
- 并发安全：按 `(thread_id, node)` 隔离计时与 token 累计，多实例 `asyncio.gather` 无串扰。

## Human-in-the-loop（Interrupt 挂起 / 审批）

敏感工具先审批后执行：

```python
from synapse_agent import HumanApprovalNode, SQLiteCheckpointSaver

app = SynapseGraph(state_schema=SynapseState, checkpoint_saver=SQLiteCheckpointSaver("ckpt.db"))
app.add_node("approval_node", HumanApprovalNode(task="tool_approval"))

@app.router("llm_node")
async def route(state):
    if state.scratchpad.get("tool_call", {}).get("action") in SENSITIVE_TOOLS:
        return "approval_node"   # 路由检测到敏感工具 → 先审批
    return "tool_node"

state = await app.run(thread)                  # 返回挂起态（_interrupt 已落盘）
decision = input("approve / 修正意见 / reject: ")
final = await app.resume(state, decision=decision, note=note)   # 或传 thread_id 从 checkpoint 恢复
```

- `InterruptSignal` 在节点/路由内抛出，主循环捕获后把 state（含恢复点）写入 checkpoint 落盘并返回挂起态；`run` 支持 `resume_from` 从挂起节点继续；
- `HumanApprovalNode`：首次进入挂起，收到 `human_decision` 后消费——`approve` 放行（note 作修正意见存 `approval_note`）、`reject` 置 `state.error`；
- `resume(state | thread_id, decision=..., note=...)`：仅凭 thread_id 也能从 SQLite/Redis checkpoint 恢复；
- 挂起信号**穿透节点重试**（不触发 max_retries）；`RedisCheckpointSaver` 惰性导入（需 `pip install redis`）；
- 演示：`python examples/approval_demo.py`（交互审批）/ `--auto`（自动放行）。

## MCP 工具接入（app/mcp_adapter.py）

把任意标准 MCP Server（**stdio / Streamable HTTP 双传输**）的工具动态接入 `ToolRegistry`（官方 **mcp SDK 2.x** 封装，ClientSession + stdio_client / streamablehttp_client）：

```python
from app.mcp_adapter import MCPToolAdapter

# stdio：拉起子进程
async with MCPToolAdapter(command=["npx", "-y", "@modelcontextprotocol/server-filesystem", "/tmp"]) as adapter:
    adapter.register_to_synapse(registry)          # 自动 tools/list + 注册全部工具
    res = await registry.acall("read_file", path="/tmp/x.txt")   # Agent 节点无缝调用

# Streamable HTTP：直连常驻 HTTP MCP server
async with MCPToolAdapter(url="http://host:port/mcp") as adapter:
    adapter.register_to_synapse(registry)
```
- **JSON Schema 直通**：MCP 工具的 `inputSchema` 直接作为参数 Schema 构建 pydantic 校验模型（`ToolRegistry.register(..., schema=...)` 新增能力），类型错误在客户端拦截；
- 返回包装：文本/图片/结构化数据统一 `MCPToolResult` → `ToolResult`；服务端 `isError` 与 RPC 超时/异常都转 `ToolResult.error`，主图不崩；
- 生命周期：`async with` / `initialize()` / `close()`，退出时关 stdin → 超时 terminate → kill，三级清理；
- Demo：`python -m app.mcp_adapter`（内置 mock stdio MCP Server 子进程，演示握手→注册→tool_executor 调用 echo/add/cat_image）。

## 真实 MCP Servers 一键接入（app/mcp_servers.py + .env）

凭据放项目根 `.env`（已 gitignore，禁止提交真实密钥），`app/mcp_servers.py` 配置驱动装配：

```bash
cp .env.example .env        # 填入你的 key（TAVILY / OPENWEATHERMAP / GITHUB / FILESYSTEM_ALLOW_LIST）
python -m app.mcp_servers                       # 全部 server：连接 + 自动注册 + 列出工具
python -m app.mcp_servers filesystem            # 指定 server
python -m app.mcp_servers all --call tavily-search --args '{"query": "深圳今天天气"}'
```

| server | npm 包 | 依赖凭据 |
| --- | --- | --- |
| filesystem | `@modelcontextprotocol/server-filesystem`（白名单目录） | `MCP_FILESYSTEM_ALLOW_LIST`（分号分隔） |
| tavily | `tavily-mcp` | `TAVILY_API_KEY` |
| github | `@modelcontextprotocol/server-github` | `GITHUB_PERSONAL_ACCESS_TOKEN` |
| weather | `@tristau/openweathermap-mcp --apikey` | `OPENWEATHERMAP_API_KEY` |

已实测：filesystem server 自动注册 14 个工具（read_file/write_file/list_directory…），`list_directory` 真实调用成功。Windows 下 `npx` 自动解析为 `node + npx-cli.js`（`.cmd` 无法被 CreateProcess 直接执行）。

## API 速查

| 方法 | 说明 |
| --- | --- |
| `add_node(name, fn, *, max_retries=0, compress=False)` / `@app.node(name)` | 注册节点 |
| `add_router(source, fn)` / `@app.router(source)` | 注册条件路由 |
| `add_edge(source, target)` | 静态边（链式调用） |
| `set_entry_point(name)` | 设置入口 |
| `add_hook(kind, fn)` / `@app.on_node_start` / `@app.on_node_end` | 钩子（同步/异步均可） |
| `await app.run(state_or_dict)` | 主执行循环，返回最终 State |
| `@registry.tool` / `registry.acall(name, **kwargs)` | 注册工具 / 异步安全调用（参数校验 + 异常捕获为 `ToolResult.error`；`safe_call` 为等价别名） |
| `SynapseGraph(..., checkpoint_saver=saver)` | 构造传入 saver 后每节点结束自动落盘（无需手挂 hook） |
| `await router.chat(messages, model=...)` | 统一多模型路由 |
| `await saver.save/load/delete/list_threads(...)` | Checkpoint 快照读写 |
| `await processor(state)`（CoTProcessor / JSONFixerNode） | 可插拔功能节点 |

## 测试

```bash
python -m pytest tests/ -v
```

631 个用例（625 通过 + 4 按需 skip，2 条历史基线失败待修，全程零真实 key）：核心引擎（线性流 / 分支纠错 / 并发隔离 / 条件跳转 / 规划 / max_steps 熔断 / 轨迹）+
工具与 MCP（内建 HTTP/SQLite / 沙箱 / 官方 SDK 适配 / 注入抵抗）+
记忆 / 审批 / 定时任务 / 生产场景 / 程序运行时（验收门 · 腐烂检测 · 摊销）+ 前端 e2e（Playwright，服务未启动自动 skip）。

## 目录结构

```
synapse-agent-portable/
├── pyproject.toml          # 打包配置（依赖：pydantic + mcp）
├── README.md
├── requirements.txt        # pip 依赖清单（setup_dev.py 使用）
├── .env.example            # 环境变量模板（复制为 .env 填 key）
├── workers.json            # 子 Agent 配置源（预置研究员/代码工）
├── app/                    # ★ 应用层：基于核心框架组装出的完整 Agent 服务
│   ├── server.py           #   Web 控制台服务端（SSE 流式 / 审批 / 轨迹 / 工具管理）
│   ├── agent_engine.py     #   真实工具 Agent 引擎（规划/执行/记忆 + HITL 审批）
│   ├── agent_worker.py     #   子 Agent（MCP server，mcp 2.x MCPServer，可被主 Agent 委派）
│   ├── workers_mgr.py      #   子 Agent 动态管理（配置驱动 CRUD）
│   ├── runtime.py          #   运行时装配与启动入口
│   ├── graph_runtime.py    #   图拓扑构建（节点/路由/边）+ 机制层节点（写承诺门/收尾质量门/验证熔断）
│   ├── session_io.py       #   会话/历史 IO（滑窗裁剪 / 摘要压缩 / 会话恢复与落盘）
│   ├── injection.py        #   动态注入统一收口（memory/plan/hist_summary 沉尾注入 + 相关性/生命周期门控）
│   ├── graph_config.json   #   图拓扑配置（节点/边/router 由 JSON 定义）
│   ├── memory_store.py     #   长期记忆库（衰减 / 纠错 retract-supersede / 图谱 link-related / 情绪）
│   ├── scheduler.py        #   定时任务调度器（守护线程扫描 automation_store，独立 thread_id 执行）
│   ├── settings_store.py   #   运行时设置持久化（最大步数 / 上下文预算，环境变量 > 文件 > 默认值）
│   ├── tools_builtin.py    #   主 Agent 内建工具实现（从 agent_engine 解耦）
│   ├── builtin_tools.py    #   兼容 shim（仅 re-export extract_image_urls）
│   ├── write_ops.py        #   写承诺门（确定性写校验）
│   ├── models_config.py    #   模型配置（provider 驱动 + 即时重注册）
│   ├── llm_registry.py     #   LLM 适配器注册（OpenAI 兼容 / 自定义）
│   ├── image_backends.py   #   生图后端（通用 OpenAI Images 兼容 / 本地 ComfyUI 双通道）
│   ├── image_config.py     #   生图配置适配层（单一源 = models.json 的 purpose:image 条目）
│   ├── mcp_adapter.py      #   MCP 客户端（官方 SDK 封装，stdio + Streamable HTTP 双传输）
│   ├── mcp_servers.py      #   MCP server 装配（离线直连 + 按需加载；comfyui 组=comfy-mcp 生图主路径，智能体自搭工作流）
│   ├── mcp_a2a_server.py   #   A2A mesh 的 MCP 接入
│   ├── a2a_client.py       #   A2A mesh 客户端（跨实例委派）
│   ├── a2a_registry.py     #   A2A 节点注册表
│   ├── a2a_server.py       #   A2A mesh 服务端
│   ├── api_chat.py         #   REST：对话（SSE）
│   ├── api_models.py       #   REST：模型配置
│   ├── api_skills.py       #   REST：技能管理
│   ├── api_files.py        #   REST：文件
│   ├── api_system.py       #   REST：系统/状态
│   ├── api_a2a.py          #   REST：A2A
│   ├── skills_lib.py       #   技能库加载/管理
│   ├── plugin_lib.py       #   插件库
│   ├── hitl_config.py      #   HITL 审批配置
│   ├── sandbox.py          #   沙箱执行
│   ├── file_ingest.py      #   文件摄取
│   ├── structured.py       #   结构化输出辅助
│   └── tasks.py            #   任务/会话管理
├── synapse_agent/          # ★ 核心分层包（四层架构，纯框架可独立复用）
│   ├── __init__.py         #   公共 API 导出面（保持 from synapse_agent import X）
│   ├── core.py             #   第 1 层 内核引擎：SynapseState / SynapseGraph / 异常体系
│   ├── tools.py            #   第 2 层 ToolRegistry：@tool 注册 + JSON Schema 提取 + safe_call
│   ├── llm.py              #   第 2 层 LLM 抽象：BaseLLMAdapter / DeepSeekAdapter / LLMRouter
│   ├── nodes.py            #   第 3 层 功能节点：CoT / JSONFixer / HumanApproval / ContextCompressor
│   ├── checkpoint.py       #   第 4 层 持久化：Memory / SQLite / Redis CheckpointSaver
│   └── tracer.py           #   可观测性：GraphTracer + OTLP/HTTP 导出
├── examples/               # 可运行演示
│   ├── demo.py             #   完整闭环 Demo
│   ├── example.py          #   快速开始示例
│   ├── approval_demo.py    #   HITL 审批流演示
│   └── tax_demo.py         #   税费计算闭环演示
├── web/                    # 前端构建产物（React SPA，index.html + assets/；源码在 frontend/）
├── frontend/               # 前端源码（Vite + React18 + TypeScript + Zustand + react-markdown）
├── tests/                  # 631 个用例（单测 + e2e，e2e 为 Playwright 脚本）
└── eval/                   # 评估体系（golden set + 评分器 + LLM-as-judge）
```

## 评估基准

<!-- EVAL-START -->

# SynapseAgent 评估基准（eval）

> 跑分时间：2026-08-25 16:24 · 模型：deepseek-v4-flash · 任务数：20
> 判定：自动 grader（关键词/正则）· 成本估算按 DeepSeek deepseek-chat 官方价

## 汇总

| 指标 | 值 |
|---|---|
| 成功率 | **95.0%**（19/20） |
| 平均耗时 | 10.83s |
| 平均 token | 31487 |
| 估算成本 | ¥0.9322 |
| 工具调用成功率（BFCL） | **87.5%**（14/16 次调用成功） |
| 同任务 N-run 一致率 | **90.0%**（10 任务全一致） |
| 可交付稳定率 pass^N | **90.0%**（10 任务 N 次全过） |

## 分任务

| 任务 | 结果 | 耗时 | token | 工具 | 步骤 |
|---|---|---|---|---|---|
| 常识·首都 | ✅ | 18.51s | 13653 | - | 4 |
| 常识·首都 | ✅ | 2.87s | 13651 | - | 4 |
| 常识·最高峰 | ✅ | 2.11s | 13635 | - | 4 |
| 常识·最高峰 | ✅ | 2.2s | 13662 | - | 4 |
| 常识·化学式 | ✅ | 2.55s | 13614 | - | 4 |
| 常识·化学式 | ✅ | 2.61s | 13621 | - | 4 |
| 数学·乘法 | ✅ | 2.17s | 13578 | - | 4 |
| 数学·乘法 | ✅ | 2.7s | 13577 | - | 4 |
| 数学·百分比 | ✅ | 2.84s | 13603 | - | 4 |
| 数学·百分比 | ✅ | 2.27s | 13586 | - | 4 |
| 数学·幂（code_exec） | ✅ | 5.89s | 27281 | code_exec | 6 |
| 数学·幂（code_exec） | ✅ | 8.23s | 27270 | code_exec | 6 |
| 工具·HTTP | ✅ | 40.61s | 102150 | powershell,http_get | 16 |
| 工具·HTTP | ✅ | 22.28s | 55930 | http_get | 12 |
| 技能·会议纪要 | ❌ | 34.06s | 102709 | find_skill,list_skills,load_skill,load_skill,load_skill | 20 |
| 技能·会议纪要 | ✅ | 47.53s | 123612 | find_skill,list_skills,list_skills,load_skill | 18 |
| 逻辑·字符串反转 | ✅ | 2.55s | 13643 | - | 4 |
| 逻辑·字符串反转 | ✅ | 3.06s | 13653 | - | 4 |
| 组合·多步计算 | ✅ | 3.88s | 13676 | - | 4 |
| 组合·多步计算 | ✅ | 7.62s | 13631 | - | 4 |

## 同任务 N-run 一致性

> 一致率 = 90.0%（10 任务中 N 次结果全一致的占比）；可交付稳定率 pass^N = 90.0%（N 次全部通过）

| 任务 | N 轮 | 通过 | 一致 | 全过 |
|---|---|---|---|---|
| 常识·首都 | 2 | 2 | ✅ | ✅ |
| 常识·最高峰 | 2 | 2 | ✅ | ✅ |
| 常识·化学式 | 2 | 2 | ✅ | ✅ |
| 数学·乘法 | 2 | 2 | ✅ | ✅ |
| 数学·百分比 | 2 | 2 | ✅ | ✅ |
| 数学·幂（code_exec） | 2 | 2 | ✅ | ✅ |
| 工具·HTTP | 2 | 2 | ✅ | ✅ |
| 技能·会议纪要 | 2 | 1 | ❌ | ❌ |
| 逻辑·字符串反转 | 2 | 2 | ✅ | ✅ |
| 组合·多步计算 | 2 | 2 | ✅ | ✅ |

<sub>基准由 `python -m eval.run_eval` 自动生成，结果写入 README「评估基准」段。</sub>

<!-- EVAL-END -->
