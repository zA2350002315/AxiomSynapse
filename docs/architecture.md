# AxiomSynapse 架构详解

## 1. 整体架构

AxiomSynapse 采用分层架构，分为四层：


```
┌─────────────────────────────────────────────────────────┐

│                    应用层 (Application)                   │

│  Web UI / API / CLI / 多智能体编排 / RAG / 评估框架      │

├─────────────────────────────────────────────────────────┤

│                    引擎层 (Engine)                        │

│  图执行引擎 / Agent 引擎 / 工具系统 / 记忆系统 / HITL     │

├─────────────────────────────────────────────────────────┤

│                    适配层 (Adapters)                      │

│  LLM 适配 / 嵌入适配 / MCP 客户端 / A2A 协议             │

├─────────────────────────────────────────────────────────┤

│                    基础设施层 (Infrastructure)             │

│  配置管理 / 错误处理 / 指标监控 / 日志 / 持久化            │

└─────────────────────────────────────────────────────────┘
```

## 2. 核心模块

### 2.1 图执行引擎 (`app/graph_runtime/`)

基于有向图的执行引擎，支持节点注册、路由、条件分支、循环、Hooks、重试、检查点。

**核心组件：**


* `SynapseGraph`：图定义和执行

* `NodeContext`：节点上下文（依赖注入）

* `build_graph()`：构建默认执行图

**默认执行流程：**


```
planner_node → llm_node → (敏感工具) approval_node → tool_node → llm_node → final_node

                ↑                                                          │

                └────────────────── 循环调用 ────────────────────────────┘
```

**节点函数 (**`nodes.py`**)：**


* `planner_node`：任务规划

* `llm_node`：LLM 调用

* `tool_node`：工具执行

* `approval_node`：人工审批

* `final_node`：最终答案生成

* `fan_node`：扇出（并行执行）

* `compress_history`：上下文摘要压缩（超阈值时 LLM 蒸馏 ≤300 字摘要）

* `verify_node`：答案验证

**辅助模块：**


* `path_guard.py`：路径归一化、文件边界契约

* `loop_guard.py`：循环防护、语义相似度锁

* `artifacts.py`：产物采集、代码块提取

* `quality_gate.py`：答案质量门

* `program_bridge.py`：程序图桥接

* `cmd_circuit.py`：命令执行熔断

### 2.2 Agent 引擎 (`app/agent_engine/`)

`ToolAgent` 主类通过显式组合模式装配 8 个领域协作服务（`app/agent_engine/services/`），原有 Mixin 保留为薄委派门面以维持 100% 向后兼容：


```
ToolAgent
├── ProgramRegistryService  (程序注册、扫描、持久化、验收门与会话收录)
├── ProgramExecutionService (程序路由、执行、腐烂自愈、编译生产)
├── AdapterService          (MCP 适配器热挂载、卸载、敏感标记与重连)
├── GuardService            (客观校验、异常序列硬锁与语义循环防护)
├── ApprovalService         (HITL 审批状态构建、超时判定与清理)
├── SessionService          (会话清理、历史压缩与状态回滚)
├── MemoryService           (对话记忆蒸馏、速览重生成与长任务存档)
└── ToolCatalogService      (工具目录、Schema 构建、死组检测与线程锁)
```

**核心能力：**


* 多轮会话管理（按 thread_id 保存状态）

* 工具注册和执行（内置工具 + MCP 外部工具）

* 人机协同（HITL 审批）

* 记忆系统（短期记忆 + 长期记忆 + 语义检索）

* 程序物化（将对话流程编译为可复用程序）

* 循环防护（防止无限循环）

### 2.3 工具系统 (`app/tools_builtin/`)

内置工具集，采用模块化拆分：


```
tools_builtin/

├── __init__.py    (注册函数 + 辅助函数)

├── tasks.py       (任务管理)

├── skills.py      (技能管理)

├── http.py        (HTTP 请求)

├── code.py        (代码执行)

├── exec.py        (Shell 执行)

├── db.py          (数据库操作)

└── extras.py      (其他工具)
```

**工具注册机制：**


```
from app.tools_builtin import register_tool

@register_tool("my_tool", description="我的自定义工具")

def my_tool(param1: str, param2: int = 0) -> str:

    return f"result: {param1} {param2}"
```

**filesystem MCP 替代（2026-09）：**

原 `@modelcontextprotocol/server-filesystem`（Node.js 子进程）反复出现启动超时，已用内建 Python 工具完全替代：

- 新增 `write_file`、`move_file`、`create_directory`、`read_file` 四个内建工具
- 文件操作工具共 9 个：read_file / read_file_lines / write_file / edit_file / move_file / delete_file / glob_files / grep_code / create_directory
- `DEFAULT_ACTIVE_GROUPS` 移除 `"filesystem"`，默认不再启动该 MCP server
- 内建工具 `source=None` 始终可见，协作角色无需改配置自动获得文件能力

### 2.4 记忆系统 (`app/memory/`)

三层记忆存储按职责拆分为 `app/memory/{schema,vectors,graph_profile,store}.py`（`app/memory_store.py` 保留兼容别名），支持多种记忆类型：

* **短期记忆**：当前会话的消息历史

* **长期记忆**：跨会话的知识存储

* **语义检索**：基于嵌入的相似度检索

* **记忆蒸馏**：自动总结和压缩历史记忆（AI 摘要 → 角色偏好 / 项目环境 / 待办 分类存储）

### 2.5 上下文工程 (`app/session_io.py`, `app/injection.py`)

多轮对话的上下文管理：

* **摘要压缩**：超过阈值时调用 LLM 生成 ≤300 字中文摘要，存入 `state.history_summary`，后续请求注入摘要替代原始历史
* **稳定锚裁剪**：保留最近 N 轮 + 系统提示 + 摘要，锚区工具输出一次性精简（已 offload 的消息跳过，保留回读路径）
* **工具输出离线化**：超过 16000 字符的工具结果自动落盘到 `workspace/tool_outputs/`，消息中保留摘要 + `read_tool_output` 回读路径
* **预算控制**：200K token 预算，前端实时用量进度条 + near_budget 预警

### 2.6 LLM 适配层 (`synapse_agent/llm_*.py`, `app/models/llm_registry.py`)

支持多种 LLM 后端：


* OpenAI 兼容 API（DeepSeek、通义千问、智谱 GLM、Ark 等）

* llama.cpp server（本地 / 局域网远程推理，OpenAI 兼容端点）

* vLLM（高性能推理）

* Ollama（本地模型）

**核心特性：**


* 统一的聊天接口

* 流式输出支持

* 自动重试和退避

* Token 使用统计

* 成本估算

### 2.7 统一运行时：三层单向栈（运行时分层收敛）

所谓三套"运行时"实际是一条**单向依赖栈**，不是三个平级系统。依赖只允许从上一层指向下层（上层 import 下层），严禁下层反向 import 上层：

```
┌─────────────────────────────────────────────┐
│ 上层  app.agent_engine/   (ToolAgent 引擎)    │
│   ToolAgent + guard/session/tools/            │
│   program/memory mixin；HITL 模式、会话、记忆  │
└─────────────────────────────────────────────┘
                    ▲  import 只允许向下
┌─────────────────────────────────────────────┐
│ 中层  app.graph_runtime/  (图装配与节点)      │
│   build_graph 图装配；nodes 节点实现；        │
│   context/program_bridge/worker_graph 等      │
└─────────────────────────────────────────────┘
                    ▲  import 只允许向下
┌─────────────────────────────────────────────┐
│ 底层  synapse_agent/  (图内核)                │
│   core(SynapseGraph/SynapseState)、llm、tools、│
│   keys、checkpoint、tracer、storage           │
└─────────────────────────────────────────────┘
```

**各层职责：**

* **底层 `synapse_agent/`（图内核）**：纯图执行原语——`SynapseGraph`/`SynapseState`、LLM 适配、工具注册、checkpoint、tracer、storage。经 grep 确认它不 import 任何 `app.*`，可独立测试与复用。
* **中层 `app.graph_runtime/`（图装配与节点）**：把内核装配成产品图——`build_graph()` 装配 planner/llm/tool/verify/fan/final 节点与 router，`nodes.py` 是节点实现，`context.py`/`program_bridge.py`/`worker_graph.py` 提供上下文注入与程序图桥接。**只允许依赖底层内核与本层中性状态。**
* **上层 `app.agent_engine/`（Agent 引擎）**：`ToolAgent` 主类，由 `guard_mixin`/`memory_mixin`/`program_mixin`/`tools_mixin`/`session_mixin` 组合而成，承载 HITL 审批模式、多轮会话、记忆蒸馏、程序物化。依赖底层内核与中层 `graph_runtime`。

**硬约束（本次收敛）：`app/graph_runtime/` 不得 import `app.agent_engine`。**

此前中层曾在函数内两处延迟 import 上层，形成反向依赖（向上依赖）：

1. `FORCE_APPROVE`（强制人工审批工具集，原为 `{"a2a_delegate"}`）——原定义在 `app/agent_engine/__init__.py`，被 `build_graph` 延迟导入后注入 `route_llm`/`tool_node`。
2. `_tool_lock_metrics`（进程级工具锁度量 dict）——原定义在 `app/agent_engine/guard_mixin.py`，被 `nodes.py` 延迟导入。

收敛后二者**定义下移到 `app/graph_runtime/__init__.py`**（紧邻 `build_graph` 使用处的中性位置），中层直接使用本地常量/状态；上层通过 **re-export** 保持向后兼容：

* `app/agent_engine/__init__.py` 中 `FORCE_APPROVE` 改为 `from app.graph_runtime import FORCE_APPROVE`，`from app.agent_engine import FORCE_APPROVE` 仍可用。
* `app/agent_engine/guard_mixin.py` 中 `_tool_lock_metrics` 改为从 `app.graph_runtime` 导入（本层写入方向合法），`from app.agent_engine.guard_mixin import _tool_lock_metrics` 仍可用；`app/api_observability.py`、`nodes.py` 的读取同步改从 `app.graph_runtime` 导入。

验证标准：`app/graph_runtime/` 目录内不再出现任何 `from app.agent_engine` / `import app.agent_engine` 的真实导入（注释/docstring 提及名字除外）。

## 3. 数据流

### 3.1 请求处理流程


```
用户请求

    ↓

API 层 (FastAPI + 通用 handler 适配器 / WebSocket 事件总线)

    ↓

Agent 引擎 (ToolAgent.run())

    ↓

图执行引擎 (build_graph → SynapseGraph.execute())

    ↓

节点执行:

  1\. planner_node: 任务规划

  2\. llm_node: LLM 生成（可能返回 tool_calls）

  3\. approval_node: 敏感工具审批（可选）

  4\. tool_node: 工具执行

  5\. llm_node: LLM 继续生成（基于工具结果）

  6\. final_node: 最终答案生成

    ↓

结果返回 (reply / tools_used / pending / error)
```

### 3.2 工具调用流程


```
LLM 返回 tool_calls

    ↓

工具参数校验（Pydantic Schema + 激进类型转换：bool→int、None→类型兜底、枚举模糊匹配；invalid_params 不触发工具锁）

    ↓

敏感工具检查 (HITL 审批)

    ↓

工具执行 (ToolRegistry.execute())

    ↓

结果回填 (role=tool + tool_call_id)

    ↓

LLM 继续生成
```

## 4. 扩展点

### 4.1 自定义节点


```
from app.graph_runtime import SynapseGraph

def my_node(state, ctx, deps):

    # 自定义节点逻辑

    return {"my_output": "result"}

graph = SynapseGraph()

graph.add_node("my_node", my_node)

graph.add_edge("start", "my_node")

graph.add_edge("my_node", "__end__")
```

### 4.2 自定义工具

参考 [自定义工具指南](./how-to/custom-tools.md)。

### 4.3 自定义模型


```
from app.llm_router import LLMRouter

class MyLLM:

    async def chat(self, messages, \*\*kwargs):

        # 自定义 LLM 调用

        return {"content": "response", "usage": {...}}

router = LLMRouter()

router.register_model("my-model", MyLLM())
```

## 5. 配置体系

统一配置管理 (`app/config.py`)，支持：


* 环境变量覆盖（前缀 `SA_`）

* 配置文件（JSON/YAML）

* 代码默认值

* 运行时动态修改

**主要配置项：**


* `graph`：图拓扑、节点超时、Token 预算

* `llm`：默认模型、温度、最大 Token

* `tools`：工具缓存、禁用名单、MCP 服务器

* `hitl`：审批模式、敏感工具名单

* `memory`：存储路径、检索 K 值

* `server`：主机、端口、后台任务限制

## 6. 可观测性


* **健康检查**：`/healthz`（存活）、`/readyz`（就绪）

* **指标监控**：Prometheus 指标（请求量、延迟、错误率、Token、成本）

* **分布式追踪**：OpenTelemetry 集成

* **结构化日志**：JSON 格式日志，带 trace_id/thread_id/node_name

* **会话回放**：完整记录每轮的输入 / 输出 / 工具调用 / 耗时

* **WebSocket 事件总线**：`/ws` 端点，支持 subscribe/unsubscribe/broadcast/ping，前端实时推送协作消息、工具状态、上下文统计

## 7. 相关文档


* [快速上手](./quickstart.md)

* [自定义工具](./how-to/custom-tools.md)

* [多智能体编排](./how-to/multi-agent.md)

* [RAG 集成](./how-to/rag-integration.md)

* [生产部署](./how-to/production-deployment.md)

* [故障排查](./how-to/troubleshooting.md)

* [API 参考](./api/README.md)