# AxiomSynapse (axiom-synapse)

**每个重复任务，编译成带验收门的确定性程序。**

> 📋
> [变更日志 CHANGELOG.md](./CHANGELOG.md)
> \| 📚
> [文档目录](./docs/README.md)
> \| 🚀
> [快速开始](./docs/quickstart.md)

实测（生产任务 memory-tidy，每日 04:00 automation，模型 ark/glm-5.3-flash）：loop 基线 **17.4k tok / 次** → 程序 **5.2k tok / 次**（**-70%**，方差 ±2.4%），交叉点第 1 次执行。



![判决实验：程序 vs loop 累计成本摊销曲线](docs/judgment_curve.svg)

> 复现：
> `python scripts/judgment_experiment.py --baseline 2 --runs 5`
> ・全量 631 用例零真实 LLM/key（625 通过 + 4 按需 skip，2 条历史基线失败待修）
> 对照系：AWM（CMU）/ ReasoningBank（Google）把轨迹经验蒸馏为
> **提示注入式**
> 策略记忆 —— 本项目把同样的经验编译为
> **带验收门的可执行程序**
> ：不止注入，还能验收（pass^N）、能对账（账本摊销）、能证伪（fail-closed 注册）。



***

生产级、工程解耦、**纯异步**、自研内核的「状态 - 突触（State-Synapse）」图驱动多智能体 AI 应用平台（核心框架 `synapse_agent/` + 应用层 `app/`）。



* **极简依赖**：运行时核心依赖仅 `pydantic>=2.0` + `mcp>=2`（官方 MCP SDK 2.x），LLM 传输内核为 **LiteLLM**（OpenAI 兼容 / Anthropic 双协议，统一重试与协议归一），核心为 `synapse_agent/` 分层包，各模块可独立复用

* **四层解耦**：内核引擎 / 工具与接口抽象 / 功能节点 / 持久化适配器，层间只通过接口与 State 通信

* **多模型路由**：`LLMRouter` 按模型名分发到 `BaseLLMAdapter` 实现；`models.json` 以 **provider 为头等概念**声明模型池（provider 定义 base\_url 与 env\_key；生效文件含本地 key，已 `.gitignore` 不入库，模板见 `models.json.example`），适配器按 provider 构建并即时重注册

* **工具自描述**：`@tool` 由函数类型注解 + Docstring 自动提取 OpenAPI/JSON Schema

* **自愈闭环**：思考流隔离（CoT）、JSON 语法 / 参数校验错误自动跳转 Fixer 纠错重试

* **认知两件套**：规划（Plan-and-Execute）/ 记忆（记忆即决策）

* **长期记忆库**：多层记忆架构 —— 重要性评分 + **时间衰减**（`score × 0.5^(idle/30d)`）、**纠错生命周期**（retract/reinstate/supersede）、**记忆图谱**（无向双链 + Dice 共现自动建链 + 定期 consolidate）、情绪标注，检索时邻接记忆一并注入

* **安全内置**：HITL 审批、输入通道分离（`<untrusted_data>` 注入防护 + 复述泄露门）、一键终止、异常序列检测、只读结果 TTL 缓存

* **Checkpoint**：内存 / SQLite / Redis 状态快照，支持按 thread\_id 恢复

* **应用层组装**：`app/` 在核心框架上落地完整 Agent 服务 ——Web 控制台（React + SSE 流式 / 审批 / 实时轨迹）、MCP 工具总线（stdio + Streamable HTTP 双传输）、A2A mesh 多智能体协作与子代理（sub-agents）委派、**定时任务调度器**（cron 语义守护线程，独立 thread\_id 执行）、技能库（`.skills/` SKILL.md 契约加载）、生图（**无写死默认后端**：`image_gen` 内建直调 OpenAI Images 兼容通道 / 本地 ComfyUI，复杂需求由智能体经 comfyui-mcp 自行搭建并运行工作流）、160+ 内置 / 外部工具

* **多智能体编排**：5 种模式（Sequential/Parallel/Debate/Vote/Hierarchical）+ 5 个预置角色，`clone_agent_for_role` 共享核心资源但隔离状态

* **RAG 知识库**：4 种分块策略 + 3 种向量存储 + BM25 混合检索，支持 PDF/DOCX/TXT/MD 文件上传与管理

* **Durable Execution**：长任务持久化 + 崩溃恢复 + 检查点，后台异步执行不阻塞对话

* **插件系统**：统一 manifest 标准 + 沙箱执行 + 预装示例插件

* **评估框架**：数据集管理 + 多维度指标 + 规则 / LLM / 人工评分

* **生产部署**：Docker/K8s/Helm + Prometheus 指标 + 优雅停机 + 健康检查

* **请求幂等性**：同一消息重复发送直接返回缓存结果，避免重复执行

* **机制层护城河**：写承诺门（确定性写校验）/ **收尾质量门**（拒绝・事实・计划・引用・泄露 5 类检查合并单道统一守门，共享重试预算，预算用尽打标放行绝不静默）/ `<untrusted_data>` 输入隔离 / 上下文压缩（规划锚定）/ 验证熔断（客观校验失败降级），工程化而非纯提示词

## 安装



```
pip install -e .              # 运行时核心依赖：pydantic + mcp

pip install -r requirements.txt   # 完整依赖（含 LiteLLM 传输内核、PDF 导出等）

pip install -e ".\\\[dev]"       # 开发依赖追加 pytest
```

## 四层架构



| 层              | 组件                                                                        | 职责                                                                                  |
| -------------- | ------------------------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| **1. 内核引擎**    | `SynapseState` / `SynapseGraph` / 异常体系                                    | 状态模型、节点注册、条件路由、异步主循环、步数熔断、Hooks、节点重试（零业务逻辑，不含任何 LLM 硬编码）                            |
| **2. 工具与接口抽象** | `ToolRegistry` / `BaseLLMAdapter` / `DeepSeekAdapter` / `LLMRouter`       | `@tool` 注册 + JSON Schema 提取 + 异步 safe\_call；LLM 调用规范化接口与多模型路由                       |
| **3. 功能节点**    | `CoTProcessor` / `JSONFixerNode` / `ContextCompressor`                    | 思考流隔离（`<thought>` → `scratchpad['thinking_logs']`）、格式修复（错误拼回 Prompt 触发重试）、上下文滑动窗口裁剪 |
| **4. 持久化适配器**  | `BaseCheckpointSaver` / `MemoryCheckpointSaver` / `SQLiteCheckpointSaver` | 状态快照序列化 / 读取，内存与 SQLite 双实现                                                         |

## 快速开始



```
import asyncio

from synapse\\\_agent import ContextCompressor, SynapseGraph, SynapseState

app = SynapseGraph(

\&#x20;   state\\\_schema=SynapseState,

\&#x20;   compressor=ContextCompressor(max\\\_turns=3),   # 进 LLM 节点前自动裁上下文

)

@app.node("llm\\\_reason", compress=True, max\\\_retries=2)

async def reasoning(state: SynapseState) -> SynapseState:

\&#x20;   # ... 调用 LLM，把结果写进 state

\&#x20;   return state

@app.router("llm\\\_reason")

async def route\\\_after\\\_reason(state: SynapseState) -> str:

\&#x20;   if state.final\\\_output:

\&#x20;       return "\\\_\\\_END\\\_\\\_"

\&#x20;   return "fix\\\_node"   # 识别到错误 → 跳转修复节点

@app.node("fix\\\_node")

async def fix\\\_node(state: SynapseState) -> SynapseState:

\&#x20;   # ... 修正上次输出

\&#x20;   return state

app.set\\\_entry\\\_point("llm\\\_reason")

app.add\\\_edge("fix\\\_node", "llm\\\_reason")

state = asyncio.run(app.run(SynapseState(thread\\\_id="task-1")))

print(state.final\\\_output)
```

## 核心概念



| 概念             | 说明                                                                                          |
| -------------- | ------------------------------------------------------------------------------------------- |
| **Node（神经元）**  | `@app.node(name)` 注册的异步 / 同步节点函数：`fn(state) -> state`                                       |
| **Router（突触）** | `@app.router(name)` 注册条件路由：`fn(state) -> 下一节点名 \| None \| "__END__"`，优先级高于静态边               |
| **Edge（静态边）**  | `app.add_edge(a, b)` 直接指定 `a -> b`                                                          |
| **Hooks**      | `@app.on_node_start` / `@app.on_node_end`，注入日志或 Checkpointing                               |
| **Compressor** | `ContextCompressor(max_turns=N)`，保留 System + 最近 N 轮，其余归档到 `scratchpad['archived_messages']` |
| **State**      | Pydantic 模型，`run()` 也接受 `dict` 自动校验                                                         |

## 容错语义



* **防死循环**：每轮执行前检查 `step_count >= max_steps`，触发则抛 `MaxStepsExceededError`（异常携带 `step_count` / `max_steps`）。

* **节点重试**：`@app.node(name, max_retries=k)` 启用指数退避重试（`retry_base_delay * 2^n`，封顶 `retry_max_delay`）。重试耗尽后异常**不向上抛出**，而是写入 `state.error`（格式 `[node] ErrorType: msg`），交由 Router / 安全节点处理；无路由时循环自然结束。

* **节点返回&#x20;**`None`：保留原地修改的 state（两种写法均可）。

* **Fail-fast 校验**：重复注册节点 / 路由冲突 / 重复静态边 / 引用未注册节点，均在注册期或路由期抛明确异常。

## 多模型路由与真实 LLM 接入

应用层推荐用 `models.json` 声明模型池（provider 为头等概念，`env_key` 指向环境变量名；本地便捷部署也可直存 key—— 生效文件含本地 key 已 `.gitignore` 不入库，模板见 `models.json.example`），适配器按 provider `base_url` + 凭据构建，传输统一走 LiteLLM：



```
{

\&#x20; "providers": {

\&#x20;   "deepseek": { "name": "DeepSeek", "base\\\_url": "https://api.deepseek.com/v1", "env\\\_key": "DEEPSEEK\\\_API\\\_KEY", "wire\\\_api": "chat" },

\&#x20;   "openrouter": { "name": "OpenRouter", "base\\\_url": "https://openrouter.ai/api/v1", "env\\\_key": "OPENROUTER\\\_API\\\_KEY", "wire\\\_api": "chat" }

\&#x20; },

\&#x20; "models": \\\[

\&#x20;   { "id": "deepseek/deepseek-v4-flash", "label": "DeepSeek V4 Flash", "provider": "deepseek", "model": "deepseek-v4-flash" },

\&#x20;   { "id": "openrouter/nemotron-3-super-120b:free", "label": "Nemotron 3 Super", "provider": "openrouter", "model": "nemotron-3-super-120b:free" }

\&#x20; ],

\&#x20; "default\\\_model": "deepseek/deepseek-v4-flash"

}
```

模型 id 一律带 provider 前缀；当前默认模型见本仓 `models.json`（`ark/glm-5.3-flash`，Volcengine Ark Plan 端点）。

框架层亦可直接注册适配器：



```
from synapse\\\_agent import DeepSeekAdapter, LLMRouter

router = LLMRouter()

router.register("deepseek-v4-flash", DeepSeekAdapter(

\&#x20;   api\\\_key=os.environ\\\["DEEPSEEK\\\_API\\\_KEY"],   # 生产环境用环境变量注入

\&#x20;   model="deepseek-v4-flash",

\&#x20;   base\\\_url="https://api.deepseek.com/v1",

))

result = await router.chat(\\\[{"role": "user", "content": "你好"}], model="deepseek-v4-flash")
```

## 完整闭环 Demo

`python examples/demo.py` 演示：用户提问 → LLM 思考 + 生成 Tool Call → 调用失败 / 参数错误 → 自动跳转 Fixer 纠错 → 重试成功 → 最终回答 → Checkpoint 恢复验证。默认用确定性 ScriptedLLM 保证闭环可复现；切真实 DeepSeek 只需把 `llm` 指向注册的 `deepseek-v4-flash` 模型。

## 真实工具 Agent（app/agent\_engine.py + app/server.py）



```
python -m app.server   # 起本地代理：http://127.0.0.1:8765
```



* **原生 function calling**：工具 Schema 经 OpenAI 兼容 `tools` 参数注入，

  模型返回结构化 `tool_calls` 直接执行，**全程无文本 JSON 解析**—— 转义、混合文本、

  花括号误判等问题从源头消失；工具结果以 `role=tool` + `tool_call_id` 回填，由 LLM 自愈或收尾；

* **按需加载（Token 控制）**：工具按 MCP server / 来源分组，`active_groups` 只注入激活组的

  Schema（默认 `["local", "filesystem", "tavily", "context7"]`，comfyui/browser/a2a 等组按需激活）；

  同时提供「**目录常驻 + Schema 按需**」动态发现 ——system prompt 带轻量工具组目录

  （未激活组标注），模型需要时先调用 `enable_tool_group("comfyui")` 元工具激活，

  下一轮自动注入该组完整 Schema，**不存在 "不知道有这个工具"**；`/api/tools` 返回

  每工具的 `source`/`active` 状态；

* **现代文件工具链**：`grep_code`（ripgrep 双引擎）/ `glob_files` / `read_file_lines` / `edit_file` /

  `web_fetch` 补齐检索与精准编辑；**只读结果 TTL 缓存**（30s，写类 / 执行类 / 委派 / 生图排除）降本提速；

* **定时任务（automation）**：`POST /api/automations` 创建一次性 / 周期任务，`app/scheduler.py`

  守护线程每 20s 扫描到期任务，在独立 thread\_id 中执行（执行中不重复触发、单次超时 900s、

  结果写回 `last_status/next_run`），配合前端设置页可视化管理；

* **历史滑窗**：每轮自动裁剪超出窗口的旧消息，且**保证不拆散 assistant (tool\_calls)/tool**

  **配对**（reject / 中断残留的孤立调用一并清理，防止下次请求 400）；工具结果默认截断 800 字符；

* **慢工具可见但警告**：`directory_tree` / `search_files` 等递归 / 全盘类工具**仍注入**但描述前

  加【慢工具警告】，模型能看到但会谨慎选择（兼顾工具完整性与避免大目录扫描卡死会话）；

  MCP 调用默认 20s 超时，传输层故障（子进程崩溃 / 管道断）连续 2 次自动下线该工具组；

  诊断：`GET /api/trace` 返回最近一次请求的节点级耗时（`SA_TRACE_ECHO=1` 直接打日志）；

* **协议细节**：assistant 消息原样回传 `reasoning_content`（DeepSeek 推理模型要求）、

  历史只保留实际执行的 `tool_calls`（保证与 tool 消息严格配对）；

* 敏感（写类）工具经 `HumanApprovalNode` 挂起，前端审批后 `resume`；

* **收尾质量统一守门**（`graph_runtime._answer_quality_gate`）：模型纯文本收尾时单道门合并检查 5 类问题 —— 无端拒答 / 事实断言无证据（强制走工具或声明来源，杜绝凭记忆编造）/ 计划步骤未完成 / 查了工具却不引用结果 / 复述 `<untrusted_data>` 泄露。合并为一条 nudge 纠正、共享重试预算（2 次），预算用尽按类别打标放行（`_unverified_answer` / `plan_incomplete`）如实标注，绝不静默放水；

* 前端（React SPA，源码 `frontend/`）经 `/api/chat` 走本地代理，**key 只存在服务端**；

  代理不可达时自动降级为本地关键词池（离线演示不中断）。

## 可观测性（GraphTracer）

基于 `on_node_start` / `on_node_end` 钩子的 Trace 组件，不侵入图内核：



```
from synapse\\\_agent import GraphTracer, OtlpHttpExporter

tracer = GraphTracer(trace\\\_file="trace.jsonl")          # 色彩轨迹 + JSONL 双通道

tracer.attach(app)

state = await app.run(...)

print(tracer.to\\\_json())          # 完整 JSON trace
```



* 事件流：`run_start → (node_start/node_end)* → run_end`，节点事件含 `step`、`duration_ms`、`status`（`error` 时标红）；

* **实时 Token 统计**：业务节点把 `LLMResult.usage` 写入 `scratchpad['last_usage']`，tracer 消费并累计（`run_end.tokens` + `tracer.token_totals(thread_id)`）；

* **工具参数快照**：工具节点写入 `scratchpad['last_tool_call']`（name/args/ok/result），彩色轨迹内联显示 `tool=get_weather({"city":"深圳"}) ✓`；

* **OpenTelemetry 打通**：`exporter=OtlpHttpExporter()`（标准库 urllib 实现 OTLP/HTTP JSON，默认推 `127.0.0.1:4318/v1/traces`），节点合并为 Span（trace\_id/span\_id/latency/usage/tool 属性）；也可自实现 `BaseSpanExporter`；

* 色彩日志：`▸ start`（黄）/ `✓ done`（绿）/ `✗ done`（红）/ `■ run_end`（紫 / 红），`color=False` 关闭 ANSI；

* 并发安全：按 `(thread_id, node)` 隔离计时与 token 累计，多实例 `asyncio.gather` 无串扰。

## Human-in-the-loop（Interrupt 挂起 / 审批）

敏感工具先审批后执行：



```
from synapse\\\_agent import HumanApprovalNode, SQLiteCheckpointSaver

app = SynapseGraph(state\\\_schema=SynapseState, checkpoint\\\_saver=SQLiteCheckpointSaver("ckpt.db"))

app.add\\\_node("approval\\\_node", HumanApprovalNode(task="tool\\\_approval"))

@app.router("llm\\\_node")

async def route(state):

\&#x20;   if state.scratchpad.get("tool\\\_call", {}).get("action") in SENSITIVE\\\_TOOLS:

\&#x20;       return "approval\\\_node"   # 路由检测到敏感工具 → 先审批

\&#x20;   return "tool\\\_node"

state = await app.run(thread)                  # 返回挂起态（\\\_interrupt 已落盘）

decision = input("approve / 修正意见 / reject: ")

final = await app.resume(state, decision=decision, note=note)   # 或传 thread\\\_id 从 checkpoint 恢复
```



* `InterruptSignal` 在节点 / 路由内抛出，主循环捕获后把 state（含恢复点）写入 checkpoint 落盘并返回挂起态；`run` 支持 `resume_from` 从挂起节点继续；

* `HumanApprovalNode`：首次进入挂起，收到 `human_decision` 后消费 ——`approve` 放行（note 作修正意见存 `approval_note`）、`reject` 置 `state.error`；

* `resume(state | thread_id, decision=..., note=...)`：仅凭 thread\_id 也能从 SQLite/Redis checkpoint 恢复；

* 挂起信号**穿透节点重试**（不触发 max\_retries）；`RedisCheckpointSaver` 惰性导入（需 `pip install redis`）；

* 演示：`python examples/approval_demo.py`（交互审批）/ `--auto`（自动放行）。

## MCP 工具接入（app/mcp\_adapter.py）

把任意标准 MCP Server（**stdio / Streamable HTTP 双传输**）的工具动态接入 `ToolRegistry`（官方 **mcp SDK 2.x** 封装，ClientSession + stdio\_client /streamablehttp\_client）：



```
from app.mcp\\\_adapter import MCPToolAdapter

\\# stdio：拉起子进程

async with MCPToolAdapter(command=\\\["npx", "-y", "@modelcontextprotocol/server-filesystem", "/tmp"]) as adapter:

\&#x20;   adapter.register\\\_to\\\_synapse(registry)          # 自动 tools/list + 注册全部工具

\&#x20;   res = await registry.acall("read\\\_file", path="/tmp/x.txt")   # Agent 节点无缝调用

\\# Streamable HTTP：直连常驻 HTTP MCP server

async with MCPToolAdapter(url="http://host:port/mcp") as adapter:

\&#x20;   adapter.register\\\_to\\\_synapse(registry)
```



* **JSON Schema 直通**：MCP 工具的 `inputSchema` 直接作为参数 Schema 构建 pydantic 校验模型（`ToolRegistry.register(..., schema=...)` 新增能力），类型错误在客户端拦截；

* 返回包装：文本 / 图片 / 结构化数据统一 `MCPToolResult` → `ToolResult`；服务端 `isError` 与 RPC 超时 / 异常都转 `ToolResult.error`，主图不崩；

* 生命周期：`async with` / `initialize()` / `close()`，退出时关 stdin → 超时 terminate → kill，三级清理；

* Demo：`python -m app.mcp_adapter`（内置 mock stdio MCP Server 子进程，演示握手→注册→tool\_executor 调用 echo/add/cat\_image）。

## 真实 MCP Servers 一键接入（app/mcp\_servers.py + .env）

凭据放项目根 `.env`（已 gitignore，禁止提交真实密钥），`app/mcp_servers.py` 配置驱动装配：



```
cp .env.example .env        # 填入你的 key（TAVILY / OPENWEATHERMAP / GITHUB / FILESYSTEM\\\_ALLOW\\\_LIST）

python -m app.mcp\\\_servers                       # 全部 server：连接 + 自动注册 + 列出工具

python -m app.mcp\\\_servers filesystem            # 指定 server

python -m app.mcp\\\_servers all --call tavily-search --args '{"query": "深圳今天天气"}'
```



| server     | npm 包                                            | 依赖凭据                              |
| ---------- | ------------------------------------------------ | --------------------------------- |
| filesystem | `@modelcontextprotocol/server-filesystem`（白名单目录） | `MCP_FILESYSTEM_ALLOW_LIST`（分号分隔） |
| tavily     | `tavily-mcp`                                     | `TAVILY_API_KEY`                  |
| github     | `@modelcontextprotocol/server-github`            | `GITHUB_PERSONAL_ACCESS_TOKEN`    |
| weather    | `@tristau/openweathermap-mcp --apikey`           | `OPENWEATHERMAP_API_KEY`          |

已实测：filesystem server 自动注册 14 个工具（read\_file/write\_file/list\_directory…），`list_directory` 真实调用成功。Windows 下 `npx` 自动解析为 `node + npx-cli.js`（`.cmd` 无法被 CreateProcess 直接执行）。

## API 速查



| 方法                                                                         | 说明                                                               |
| -------------------------------------------------------------------------- | ---------------------------------------------------------------- |
| `add_node(name, fn, *, max_retries=0, compress=False)` / `@app.node(name)` | 注册节点                                                             |
| `add_router(source, fn)` / `@app.router(source)`                           | 注册条件路由                                                           |
| `add_edge(source, target)`                                                 | 静态边（链式调用）                                                        |
| `set_entry_point(name)`                                                    | 设置入口                                                             |
| `add_hook(kind, fn)` / `@app.on_node_start` / `@app.on_node_end`           | 钩子（同步 / 异步均可）                                                    |
| `await app.run(state_or_dict)`                                             | 主执行循环，返回最终 State                                                 |
| `@registry.tool` / `registry.acall(name, **kwargs)`                        | 注册工具 / 异步安全调用（参数校验 + 异常捕获为 `ToolResult.error`；`safe_call` 为等价别名） |
| `SynapseGraph(..., checkpoint_saver=saver)`                                | 构造传入 saver 后每节点结束自动落盘（无需手挂 hook）                                 |
| `await router.chat(messages, model=...)`                                   | 统一多模型路由                                                          |
| `await saver.save/load/delete/list_threads(...)`                           | Checkpoint 快照读写                                                  |
| `await processor(state)`（CoTProcessor / JSONFixerNode）                     | 可插拔功能节点                                                          |

## 测试



```
python -m pytest tests/ -v
```

783 个用例（625 通过 + 4 按需 skip，2 条历史基线失败待修，全程零真实 key）：核心引擎（线性流 / 分支纠错 / 并发隔离 / 条件跳转 / 规划 /max\_steps 熔断 / 轨迹）+

工具与 MCP（内建 HTTP/SQLite/ 沙箱 / 官方 SDK 适配 / 注入抵抗）+

记忆 / 审批 / 定时任务 / 生产场景 / 程序运行时（验收门・腐烂检测・摊销）+ 前端 e2e（Playwright，服务未启动自动 skip）。

## 目录结构



```
axiom-synapse/

├── pyproject.toml          # 打包配置（依赖：pydantic + mcp）

├── README.md

├── CHANGELOG.md            # 变更日志

├── requirements.txt        # pip 依赖清单

├── .env.example            # 环境变量模板（复制为 .env 填 key）

├── .gitignore              # Git 忽略规则

├── docker-compose.yml      # Docker 一键启动（简化版）

├── start\_with\_integrations.py  # 推荐启动入口（默认启用全部集成）

├── workers.json            # 子 Agent 配置源（预置研究员/代码工）

├── app/                    # ★ 应用层：基于核心框架组装出的完整 Agent 服务

│   ├── server.py           #   Web 控制台服务端（SSE 流式 / 统一响应 / 审批 / 轨迹）

│   ├── config.py           #   统一配置（pydantic-settings，SA\_ 前缀环境变量）

│   ├── errors.py           #   结构化错误体系（Transient/Permanent/StateError）

│   ├── prompts.py          #   系统提示词 V3（借鉴 Claude Code 设计）

│   ├── integration.py      #   新模块统一集成入口（RAG/多智能体/插件/可观测性/Durable）

│   ├── runtime.py          #   运行时装配与启动入口

│   ├── agent\_engine/       #   真实工具 Agent 引擎包（P0-1 拆分）

│   ├── graph\_runtime/      #   图运行时包（P0-1 拆分）

│   ├── tools\_builtin/      #   内建工具包（P0-1 拆分）

│   ├── tools\_extra/        #   预构建工具集（web/database/email/calendar/file/git/api）

│   ├── orchestration/      #   多智能体编排（5 模式 + 5 角色 + clone\_agent\_for\_role）

│   ├── rag/                #   RAG 流水线（4 分块 + 3 向量存储 + BM25 混合检索）

│   ├── eval/               #   评估框架（数据集/运行器/指标/评分器/报告）

│   ├── durable\_execution/  #   Durable Execution（长任务持久化 + 恢复）

│   ├── plugins/            #   新插件系统（manifest/manager/sandbox）

│   ├── security/           #   安全合规（RBAC/APIKey/内容安全/审计日志）

│   ├── performance/        #   性能优化（Batch/ConnectionPool/LRU/RequestMerger）

│   ├── schema/             #   类型安全与 Schema 演化

│   ├── program/            #   程序物化（producer/verifier/router/registry）

│   ├── agent\_worker.py     #   子 Agent（MCP server，可被主 Agent 委派）

│   ├── session\_io.py       #   会话/历史 IO（滑窗裁剪 / 摘要压缩 / 会话恢复）

│   ├── injection.py        #   动态注入统一收口（续跑提示隔离）

│   ├── memory\_store.py     #   长期记忆库（衰减 / 纠错 / 图谱 / 情绪）

│   ├── scheduler.py        #   定时任务调度器

│   ├── models\_config.py    #   模型配置（provider 驱动 + 即时重注册）

│   ├── mcp\_adapter.py      #   MCP 客户端（stdio + Streamable HTTP，工具常驻）

│   ├── mcp\_servers.py      #   MCP server 装配

│   ├── a2a\_client.py       #   A2A mesh 客户端（跨实例委派）

│   ├── a2a\_server.py       #   A2A mesh 服务端

│   ├── api\_chat.py         #   REST：对话（SSE + 请求幂等性）

│   ├── api\_system.py       #   REST：系统/状态/评估/安全/Durable

│   ├── skills\_lib.py       #   技能库加载/管理

│   ├── plugin\_lib.py       #   老插件库（兼容前端 /api/plugins）

│   ├── health.py           #   健康检查端点（/healthz /readyz）

│   ├── metrics.py          #   Prometheus 指标

│   ├── graceful\_shutdown.py#   优雅停机

│   ├── tracing.py          #   分布式追踪（OpenTelemetry）

│   ├── structured\_logging.py # 结构化日志

│   ├── session\_replay.py   #   会话回放

│   └── ...                 #   其他模块

├── synapse\_agent/          # ★ 核心分层包（四层架构，纯框架可独立复用）

│   ├── core.py             #   第 1 层 内核引擎：SynapseState / SynapseGraph / 异常体系

│   ├── tools.py            #   第 2 层 ToolRegistry：@tool 注册 + Schema 提取 + safe\_call

│   ├── llm.py              #   第 2 层 LLM 抽象：BaseLLMAdapter / LLMRouter（timeout 180s）

│   ├── nodes.py            #   第 3 层 功能节点

│   ├── checkpoint.py       #   第 4 层 持久化

│   └── tracer.py           #   可观测性

├── examples/               # 可运行演示（01\_simple\_chat / 02\_tool\_calling / 03\_multi\_agent / 04\_rag）

├── docs/                   # 文档（quickstart / architecture / DEPLOY / api / how-to）

├── deploy/                 # 生产部署套件（docker-compose / Dockerfile / k8s Helm）

├── data/                   # 运行时数据（gitignore，含预装插件 data/plugins/）

├── programs/               # 物化程序存储（gitignore）

├── web/                    # 前端构建产物（源码在 frontend/）

├── frontend/               # 前端源码（Vite + React18 + TypeScript + Zustand）

├── mcp-runtime/            # MCP 运行时（Node.js）

└── tests/                  # 783 个用例（单测 + e2e）
```

## 评估基准

# AxiomSynapse 评估基准（eval）

> 跑分时间：2026-08-25 16:24・模型：deepseek-v4-flash・任务数：20
> 判定：自动 grader（关键词 / 正则）・成本估算按 DeepSeek deepseek-chat 官方价

## 汇总



| 指标            | 值                      |
| ------------- | ---------------------- |
| 成功率           | **95.0%**（19/20）       |
| 平均耗时          | 10.83s                 |
| 平均 token      | 31487                  |
| 估算成本          | ¥0.9322                |
| 工具调用成功率（BFCL） | **87.5%**（14/16 次调用成功） |
| 同任务 N-run 一致率 | **90.0%**（10 任务全一致）    |
| 可交付稳定率 pass^N | **90.0%**（10 任务 N 次全过） |

## 分任务



| 任务               | 结果 | 耗时     | token  | 工具                                                           | 步骤 |
| ---------------- | -- | ------ | ------ | ------------------------------------------------------------ | -- |
| 常识・首都            | ✅  | 18.51s | 13653  | -                                                            | 4  |
| 常识・首都            | ✅  | 2.87s  | 13651  | -                                                            | 4  |
| 常识・最高峰           | ✅  | 2.11s  | 13635  | -                                                            | 4  |
| 常识・最高峰           | ✅  | 2.2s   | 13662  | -                                                            | 4  |
| 常识・化学式           | ✅  | 2.55s  | 13614  | -                                                            | 4  |
| 常识・化学式           | ✅  | 2.61s  | 13621  | -                                                            | 4  |
| 数学・乘法            | ✅  | 2.17s  | 13578  | -                                                            | 4  |
| 数学・乘法            | ✅  | 2.7s   | 13577  | -                                                            | 4  |
| 数学・百分比           | ✅  | 2.84s  | 13603  | -                                                            | 4  |
| 数学・百分比           | ✅  | 2.27s  | 13586  | -                                                            | 4  |
| 数学・幂（code\_exec） | ✅  | 5.89s  | 27281  | code\_exec                                                   | 6  |
| 数学・幂（code\_exec） | ✅  | 8.23s  | 27270  | code\_exec                                                   | 6  |
| 工具・HTTP          | ✅  | 40.61s | 102150 | powershell,http\_get                                         | 16 |
| 工具・HTTP          | ✅  | 22.28s | 55930  | http\_get                                                    | 12 |
| 技能・会议纪要          | ❌  | 34.06s | 102709 | find\_skill,list\_skills,load\_skill,load\_skill,load\_skill | 20 |
| 技能・会议纪要          | ✅  | 47.53s | 123612 | find\_skill,list\_skills,list\_skills,load\_skill            | 18 |
| 逻辑・字符串反转         | ✅  | 2.55s  | 13643  | -                                                            | 4  |
| 逻辑・字符串反转         | ✅  | 3.06s  | 13653  | -                                                            | 4  |
| 组合・多步计算          | ✅  | 3.88s  | 13676  | -                                                            | 4  |
| 组合・多步计算          | ✅  | 7.62s  | 13631  | -                                                            | 4  |

## 同任务 N-run 一致性

> 一致率 = 90.0%（10 任务中 N 次结果全一致的占比）；可交付稳定率 pass^N = 90.0%（N 次全部通过）



| 任务               | N 轮 | 通过 | 一致 | 全过 |
| ---------------- | --- | -- | -- | -- |
| 常识・首都            | 2   | 2  | ✅  | ✅  |
| 常识・最高峰           | 2   | 2  | ✅  | ✅  |
| 常识・化学式           | 2   | 2  | ✅  | ✅  |
| 数学・乘法            | 2   | 2  | ✅  | ✅  |
| 数学・百分比           | 2   | 2  | ✅  | ✅  |
| 数学・幂（code\_exec） | 2   | 2  | ✅  | ✅  |
| 工具・HTTP          | 2   | 2  | ✅  | ✅  |
| 技能・会议纪要          | 2   | 1  | ❌  | ❌  |
| 逻辑・字符串反转         | 2   | 2  | ✅  | ✅  |
| 组合・多步计算          | 2   | 2  | ✅  | ✅  |

基准由 `python -m eval.run_eval` 自动生成，结果写入 README「评估基准」段。