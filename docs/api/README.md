# API 参考

## 概述

AxiomSynapse 基于 FastAPI 提供 RESTful API + WebSocket，支持对话、工具调用、会话管理、多智能体编排、RAG 检索等功能。原有 handler 通过通用适配器零改动接入 FastAPI 路由，自动生成 OpenAPI 文档（`/docs`）。

**基础 URL：** `http://localhost:8765`

**内容类型：** `application/json`

## 统一响应格式

所有接口统一返回以下格式：

**成功响应：**



```
{

&#x20; "ok": true,

&#x20; "request\_id": "req\_abc123",

&#x20; "data": { ... }

}
```

**错误响应：**



```
{

&#x20; "ok": false,

&#x20; "error": "错误描述",

&#x20; "error\_code": "INVALID\_PARAM",

&#x20; "message": "详细错误信息",

&#x20; "request\_id": "req\_abc123"

}
```

**流式响应（SSE）：**



* `Accept: text/event-stream` 触发 SSE 流式输出

* 事件类型：`token`（内容增量）、`token_reset`（新一轮重置）、`reasoning`（思考过程）、`trace`（轨迹事件）、`pending`（等待审批）、`done`（完成）、`error`（错误）

* 心跳：每 10 秒发送 `: ping` 注释保持连接

### WebSocket 事件总线

**端点：** `ws://localhost:8765/ws`

实时推送协作消息、工具状态、上下文统计等事件，替代前端轮询。

**客户端协议（JSON）：**

```json
// 订阅频道
{"action": "subscribe", "channel": "collab:room_1"}
// 取消订阅
{"action": "unsubscribe", "channel": "collab:room_1"}
// 广播消息
{"action": "broadcast", "channel": "collab:room_1", "payload": {"type": "message", ...}}
// 心跳
{"action": "ping"}
// 人机协同决策
{"action": "hitl_decision", "decision": "approve", "tool_call_id": "xxx"}
```

**服务端推送事件：** `message`（新消息）、`tool_status`（工具状态变更）、`context_stats`（上下文用量更新）、`collab_event`（协作事件）、`pong`（心跳响应）。


## 1. 对话 API

### 1.1 发送消息

**POST** `/api/chat`

发送消息给 Agent，获取回复。

**请求体：**



```
{

&#x20; "thread\_id": "session-1",

&#x20; "messages": \[

&#x20;   {"role": "user", "content": "你好，请介绍一下你自己"}

&#x20; ],

&#x20; "model": "ark/glm-5.3-flash",

&#x20; "message\_id": "msg\_001"

}
```

**参数说明：**



| 参数          | 类型     | 必填 | 说明                             |
| ----------- | ------ | -- | ------------------------------ |
| thread\_id  | string | 是  | 会话 ID，用于多轮对话                   |
| messages    | array  | 是  | 消息数组，按 OpenAI 格式，取最后一条 user 消息 |
| model       | string | 否  | 使用的模型，默认使用配置的默认模型              |
| message\_id | string | 否  | 消息唯一 ID，用于请求幂等性（重复消息直接返回缓存结果）  |

**请求幂等性：** 同一 `thread_id` 下相同 `message_id`（或相同用户消息内容）的重复请求会直接返回缓存结果，不重复执行。

**响应（非流式）：**



```
{

&#x20; "ok": true,

&#x20; "request\_id": "req\_abc123",

&#x20; "data": {

&#x20;   "reply": "你好！我是 AxiomSynapse...",

&#x20;   "tools\_used": \[],

&#x20;   "tool\_calls": \[],

&#x20;   "images": \[],

&#x20;   "step\_count": 3,

&#x20;   "degraded": false,

&#x20;   "memories\_used": 0,

&#x20;   "thinking\_logs": \[],

&#x20;   "skills\_used": \[],

&#x20;   "engine\_warns": \[],

&#x20;   "plan": \[],

&#x20;   "a2a\_delegations": \[]

&#x20; }

}
```

### 1.2 恢复会话

**POST** `/api/resume`

对当前待审批项提交决定。`approval_id` 来自待审批响应或 SSE 的 `pending` 事件。缺少 ID 或旧 ID 与当前项不符时，接口返回当前审批项供客户端刷新。每项新审批需要单独提交决定。

**请求体：**



```
{

  "thread_id": "session-1",
  "approval_id": "c040798b2d104616b9aa2bda5498c6e9",
  "decision": "approve",
  "note": "同意执行"

}
```

### 1.3 停止会话

**POST** `/api/stop`

停止正在执行的会话。

**请求体：**



```
{

&#x20; "thread\_id": "session-1"

}
```

## 2. 会话 API

### 2.1 获取会话列表

**GET** `/api/sessions`

**响应：**



```
{

&#x20; "sessions": \[

&#x20;   {

&#x20;     "thread\_id": "session-1",

&#x20;     "created\_at": "2024-01-01T00:00:00Z",

&#x20;     "updated\_at": "2024-01-01T00:05:00Z",

&#x20;     "message\_count": 10,

&#x20;     "last\_message": "你好"

&#x20;   }

&#x20; ]

}
```

### 2.2 获取会话详情

**GET** `/api/sessions/{thread_id}`

### 2.3 删除会话

**DELETE** `/api/sessions/{thread_id}`

## 3. 工具 API

### 3.1 获取工具列表

**GET** `/api/tools`

**响应：**



```
{

&#x20; "tools": \[

&#x20;   {

&#x20;     "name": "web\_search",

&#x20;     "description": "搜索互联网",

&#x20;     "parameters": {

&#x20;       "type": "object",

&#x20;       "properties": {

&#x20;         "query": {"type": "string", "description": "搜索关键词"}

&#x20;       },

&#x20;       "required": \["query"]

&#x20;     },

&#x20;     "tags": \["web"],

&#x20;     "sensitive": false

&#x20;   }

&#x20; ]

}
```

### 3.2 执行工具

**POST** `/api/tools/execute`

**请求体：**



```
{

&#x20; "tool\_name": "web\_search",

&#x20; "parameters": {

&#x20;   "query": "人工智能"

&#x20; }

}
```

## 4. 记忆 API

### 4.1 添加记忆

**POST** `/api/memory`

**请求体：**



```
{

&#x20; "content": "用户喜欢 Python 编程",

&#x20; "metadata": {

&#x20;   "type": "preference",

&#x20;   "user\_id": "user-1"

&#x20; }

}
```

### 4.2 检索记忆

**GET** `/api/memory/search?query=编程&top_k=5`

### 4.3 删除记忆

**DELETE** `/api/memory/{memory_id}`

## 5. RAG API

### 5.1 添加文档

**POST** `/api/rag/documents`

**请求体：**



```
{

&#x20; "documents": \[

&#x20;   {

&#x20;     "id": "doc-1",

&#x20;     "content": "Python 是一种高级编程语言...",

&#x20;     "metadata": {"source": "wiki"}

&#x20;   }

&#x20; ]

}
```

### 5.2 检索文档

**POST** `/api/rag/search`

**请求体：**



```
{

&#x20; "query": "什么是 Python？",

&#x20; "top\_k": 5,

&#x20; "rewrite": true,

&#x20; "rerank": true

}
```

**响应：**



```
{

&#x20; "query": "什么是 Python？",

&#x20; "rewritten\_query": "Python 编程语言介绍",

&#x20; "contexts": \[

&#x20;   "Python 是一种高级编程语言..."

&#x20; ],

&#x20; "results": \[

&#x20;   {

&#x20;     "id": "doc-1",

&#x20;     "text": "Python 是一种高级编程语言...",

&#x20;     "score": 0.95,

&#x20;     "metadata": {"source": "wiki"}

&#x20;   }

&#x20; ]

}
```

## 6. 多智能体编排 API

### 6.1 创建编排任务

**POST** `/api/orchestration/run`

**请求体：**



```
{

&#x20; "mode": "parallel",

&#x20; "agents": \[

&#x20;   {"name": "researcher", "role": "researcher"},

&#x20;   {"name": "coder", "role": "coder"},

&#x20;   {"name": "writer", "role": "writer"}

&#x20; ],

&#x20; "message": "请分析人工智能的影响",

&#x20; "config": {

&#x20;   "max\_concurrent": 3

&#x20; }

}
```

**响应：**



```
{

&#x20; "mode": "parallel",

&#x20; "final\_answer": "## researcher\n...\n\n## coder\n...",

&#x20; "agent\_results": {

&#x20;   "researcher": {"reply": "...", "error": null},

&#x20;   "coder": {"reply": "...", "error": null}

&#x20; },

&#x20; "errors": \[],

&#x20; "metadata": {"agent\_count": 3}

}
```

## 7. 评估 API

### 7.1 运行评估

**POST** `/api/eval/run`

**请求体：**



```
{

&#x20; "dataset\_name": "example",

&#x20; "dataset\_version": "1.0.0",

&#x20; "scorer\_type": "rule",

&#x20; "max\_concurrent": 4,

&#x20; "limit": 10

}
```

**响应：**



```
{

&#x20; "dataset\_name": "example",

&#x20; "total\_samples": 10,

&#x20; "completed\_samples": 10,

&#x20; "failed\_samples": 0,

&#x20; "metrics": {

&#x20;   "accuracy": 0.9,

&#x20;   "tool\_call\_success\_rate": 1.0,

&#x20;   "avg\_steps": 2.5,

&#x20;   "avg\_latency": 3.2,

&#x20;   "avg\_tokens": 500,

&#x20;   "avg\_cost": 0.005,

&#x20;   "error\_rate": 0.0

&#x20; },

&#x20; "duration": 32.5

}
```

## 8. 健康检查 API

### 8.1 存活检查

**GET** `/healthz`

**响应：**



```
{

&#x20; "status": "healthy",

&#x20; "checks": {

&#x20;   "process": {"status": "healthy"}

&#x20; },

&#x20; "version": "1.0.0",

&#x20; "timestamp": 1704067200.0

}
```

### 8.2 就绪检查

**GET** `/readyz`

**响应：**



```
{

&#x20; "status": "healthy",

&#x20; "checks": {

&#x20;   "redis": {"status": "ready"},

&#x20;   "vector\_store": {"status": "ready"},

&#x20;   "uptime": {"status": "ready", "uptime\_seconds": 3600}

&#x20; },

&#x20; "version": "1.0.0"

}
```

## 9. 指标 API

### 9.1 Prometheus 指标

**GET** `/metrics`

返回 Prometheus 格式的指标数据。

**主要指标：**



* `synapse_agent_requests_total`：请求总量

* `synapse_agent_request_duration_seconds`：请求延迟

* `synapse_agent_errors_total`：错误数

* `synapse_agent_llm_calls_total`：LLM 调用数

* `synapse_agent_tokens_total`：Token 消耗

* `synapse_agent_cost_estimate_total`：成本估算

* `synapse_agent_tool_calls_total`：工具调用数

* `synapse_agent_active_sessions`：活跃会话数

## 10. 日志 API

### 10.1 获取运行日志

**GET** `/api/logs?limit=100&offset=0`

**响应：**



```
{

&#x20; "entries": \[

&#x20;   {

&#x20;     "ts": 1704067200.0,

&#x20;     "text": "请求处理完成",

&#x20;     "level": "info",

&#x20;     "seq": 1,

&#x20;     "f": {"thread\_id": "session-1"}

&#x20;   }

&#x20; ],

&#x20; "total": 1000,

&#x20; "offset": 0,

&#x20; "limit": 100

}
```

## 11. 图执行 API

### 11.1 获取图定义

**GET** `/api/graph`

### 11.2 导出图

**GET** `/api/graph/export?format=json`

## 12. 错误响应格式

所有 API 错误返回统一格式：



```
{

&#x20; "error\_code": "INVALID\_ARGUMENT",

&#x20; "message": "缺少必填参数 thread\_id",

&#x20; "category": "permanent",

&#x20; "retryable": false,

&#x20; "details": {

&#x20;   "field": "thread\_id",

&#x20;   "reason": "required"

&#x20; },

&#x20; "trace\_id": "abc123",

&#x20; "context": {

&#x20;   "thread\_id": null,

&#x20;   "node\_name": "api\_handler"

&#x20; }

}
```

**错误码说明：**



| 错误码                   | 类别        | 说明       |
| --------------------- | --------- | -------- |
| NETWORK\_ERROR        | transient | 网络错误，可重试 |
| TIMEOUT\_ERROR        | transient | 超时，可重试   |
| RATE\_LIMIT\_ERROR    | transient | 频率限制，可重试 |
| INVALID\_ARGUMENT     | permanent | 参数错误     |
| AUTHENTICATION\_ERROR | permanent | 认证失败     |
| PERMISSION\_DENIED    | permanent | 权限不足     |
| NOT\_FOUND            | permanent | 资源不存在    |
| STATE\_INCONSISTENT   | state     | 状态不一致    |
| INTERNAL\_ERROR       | unknown   | 内部错误     |

## 13. 相关文档



* [快速上手](../quickstart.md)

* [架构详解](../architecture.md)

* [自定义工具](../how-to/custom-tools.md)

* [多智能体编排](../how-to/multi-agent.md)

* [RAG 集成](../how-to/rag-integration.md)

* [生产部署](../how-to/production-deployment.md)
