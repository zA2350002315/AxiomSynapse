# SynapseAgent 架构详解

## 1. 整体架构

SynapseAgent 采用分层架构，分为四层：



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
planner\_node → llm\_node → (敏感工具) approval\_node → tool\_node → llm\_node → final\_node

&#x20;               ↑                                                          │

&#x20;               └────────────────── 循环调用 ────────────────────────────┘
```

**节点函数 (**`nodes.py`**)：**



* `planner_node`：任务规划

* `llm_node`：LLM 调用

* `tool_node`：工具执行

* `approval_node`：人工审批

* `final_node`：最终答案生成

* `fan_node`：扇出（并行执行）

* `verify_node`：答案验证

**辅助模块：**



* `path_guard.py`：路径归一化、文件边界契约

* `loop_guard.py`：循环防护、语义相似度锁

* `artifacts.py`：产物采集、代码块提取

* `quality_gate.py`：答案质量门

* `program_bridge.py`：程序图桥接

* `cmd_circuit.py`：命令执行熔断

### 2.2 Agent 引擎 (`app/agent_engine/`)

`ToolAgent` 主类，采用 Mixin 模式拆分：



```
ToolAgent

├── ProgramMixin    (程序管理：27个方法)

├── SessionMixin    (会话管理：9个方法)

├── ToolsMixin      (工具管理：6个方法+7个类常量)

├── GuardMixin      (异常检测：3个方法)

└── MemoryMixin     (记忆蒸馏：4个方法+4个类常量)
```

**核心能力：**



* 多轮会话管理（按 thread\_id 保存状态）

* 工具注册和执行（内置工具 + MCP 外部工具）

* 人机协同（HITL 审批）

* 记忆系统（短期记忆 + 长期记忆 + 语义检索）

* 程序物化（将对话流程编译为可复用程序）

* 循环防护（防止无限循环）

### 2.3 工具系统 (`app/tools_builtin/`)

内置工具集，采用模块化拆分：



```
tools\_builtin/

├── \_\_init\_\_.py    (注册函数 + 辅助函数)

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
from app.tools\_builtin import register\_tool

@register\_tool("my\_tool", description="我的自定义工具")

def my\_tool(param1: str, param2: int = 0) -> str:

&#x20;   return f"result: {param1} {param2}"
```

### 2.4 记忆系统 (`app/memory_store.py`)

支持多种记忆类型：



* **短期记忆**：当前会话的消息历史

* **长期记忆**：跨会话的知识存储

* **语义检索**：基于嵌入的相似度检索

* **记忆蒸馏**：自动总结和压缩历史记忆

### 2.5 LLM 适配层 (`app/llm_router.py`, `app/adapters/`)

支持多种 LLM 后端：



* OpenAI 兼容 API（DeepSeek、通义千问、智谱等）

* Ollama（本地模型）

* vLLM（高性能推理）

* llama.cpp（轻量级推理）

**核心特性：**



* 统一的聊天接口

* 流式输出支持

* 自动重试和退避

* Token 使用统计

* 成本估算

## 3. 数据流

### 3.1 请求处理流程



```
用户请求

&#x20;   ↓

API 层 (server.py / api\_chat.py)

&#x20;   ↓

Agent 引擎 (ToolAgent.run())

&#x20;   ↓

图执行引擎 (build\_graph → SynapseGraph.execute())

&#x20;   ↓

节点执行:

&#x20; 1\. planner\_node: 任务规划

&#x20; 2\. llm\_node: LLM 生成（可能返回 tool\_calls）

&#x20; 3\. approval\_node: 敏感工具审批（可选）

&#x20; 4\. tool\_node: 工具执行

&#x20; 5\. llm\_node: LLM 继续生成（基于工具结果）

&#x20; 6\. final\_node: 最终答案生成

&#x20;   ↓

结果返回 (reply / tools\_used / pending / error)
```

### 3.2 工具调用流程



```
LLM 返回 tool\_calls

&#x20;   ↓

工具参数校验 (Schema 验证)

&#x20;   ↓

敏感工具检查 (HITL 审批)

&#x20;   ↓

工具执行 (ToolRegistry.execute())

&#x20;   ↓

结果回填 (role=tool + tool\_call\_id)

&#x20;   ↓

LLM 继续生成
```

## 4. 扩展点

### 4.1 自定义节点



```
from app.graph\_runtime import SynapseGraph

def my\_node(state, ctx, deps):

&#x20;   # 自定义节点逻辑

&#x20;   return {"my\_output": "result"}

graph = SynapseGraph()

graph.add\_node("my\_node", my\_node)

graph.add\_edge("start", "my\_node")

graph.add\_edge("my\_node", "\_\_end\_\_")
```

### 4.2 自定义工具

参考 [自定义工具指南](./how-to/custom-tools.md)。

### 4.3 自定义模型



```
from app.llm\_router import LLMRouter

class MyLLM:

&#x20;   async def chat(self, messages, \*\*kwargs):

&#x20;       # 自定义 LLM 调用

&#x20;       return {"content": "response", "usage": {...}}

router = LLMRouter()

router.register\_model("my-model", MyLLM())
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

* **结构化日志**：JSON 格式日志，带 trace\_id/thread\_id/node\_name

* **会话回放**：完整记录每轮的输入 / 输出 / 工具调用 / 耗时

## 7. 相关文档



* [快速上手](./quickstart.md)

* [自定义工具](./how-to/custom-tools.md)

* [多智能体编排](./how-to/multi-agent.md)

* [RAG 集成](./how-to/rag-integration.md)

* [生产部署](./how-to/production-deployment.md)

* [故障排查](./how-to/troubleshooting.md)

* [API 参考](./api/README.md)