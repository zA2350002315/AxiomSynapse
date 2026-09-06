# API 参考

## 概述

AxiomSynapse 提供 RESTful API，支持对话、工具调用、会话管理、多智能体编排、RAG 检索等功能。

**基础 URL：** `http://localhost:8765`

**内容类型：** `application/json`

## 统一响应格式

所有接口统一返回以下格式：

**成功响应：**
```json
{
  "ok": true,
  "request_id": "req_abc123",
  "data": { ... }
}
```

**错误响应：**
```json
{
  "ok": false,
  "error": "错误描述",
  "error_code": "INVALID_PARAM",
  "message": "详细错误信息",
  "request_id": "req_abc123"
}
```

**流式响应（SSE）：**
- `Accept: text/event-stream` 触发 SSE 流式输出
- 事件类型：`token`（内容增量）、`token_reset`（新一轮重置）、`reasoning`（思考过程）、`trace`（轨迹事件）、`pending`（等待审批）、`done`（完成）、`error`（错误）
- 心跳：每 10 秒发送 `: ping` 注释保持连接

## 1. 对话 API

### 1.1 发送消息

**POST** `/api/chat`

发送消息给 Agent，获取回复。

**请求体：**
```json
{
  "thread_id": "session-1",
  "messages": [
    {"role": "user", "content": "你好，请介绍一下你自己"}
  ],
  "model": "ark/glm-5.3-flash",
  "message_id": "msg_001"
}
```

**参数说明：**
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| thread_id | string | 是 | 会话 ID，用于多轮对话 |
| messages | array | 是 | 消息数组，按 OpenAI 格式，取最后一条 user 消息 |
| model | string | 否 | 使用的模型，默认使用配置的默认模型 |
| message_id | string | 否 | 消息唯一 ID，用于请求幂等性（重复消息直接返回缓存结果） |

**请求幂等性：** 同一 `thread_id` 下相同 `message_id`（或相同用户消息内容）的重复请求会直接返回缓存结果，不重复执行。

**响应（非流式）：**
```json
{
  "ok": true,
  "request_id": "req_abc123",
  "data": {
    "reply": "你好！我是 AxiomSynapse...",
    "tools_used": [],
    "tool_calls": [],
    "images": [],
    "step_count": 3,
    "degraded": false,
    "memories_used": 0,
    "thinking_logs": [],
    "skills_used": [],
    "engine_warns": [],
    "plan": [],
    "a2a_delegations": []
  }
}
```

### 1.2 恢复会话

**POST** `/api/resume`

恢复被 HITL 暂停的会话。

**请求体：**
```json
{
  "thread_id": "session-1",
  "approved": true,
  "comment": "同意执行"
}
```

### 1.3 停止会话

**POST** `/api/stop`

停止正在执行的会话。

**请求体：**
```json
{
  "thread_id": "session-1"
}
```

## 2. 会话 API

### 2.1 获取会话列表

**GET** `/api/sessions`

**响应：**
```json
{
  "sessions": [
    {
      "thread_id": "session-1",
      "created_at": "2024-01-01T00:00:00Z",
      "updated_at": "2024-01-01T00:05:00Z",
      "message_count": 10,
      "last_message": "你好"
    }
  ]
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
```json
{
  "tools": [
    {
      "name": "web_search",
      "description": "搜索互联网",
      "parameters": {
        "type": "object",
        "properties": {
          "query": {"type": "string", "description": "搜索关键词"}
        },
        "required": ["query"]
      },
      "tags": ["web"],
      "sensitive": false
    }
  ]
}
```

### 3.2 执行工具

**POST** `/api/tools/execute`

**请求体：**
```json
{
  "tool_name": "web_search",
  "parameters": {
    "query": "人工智能"
  }
}
```

## 4. 记忆 API

### 4.1 添加记忆

**POST** `/api/memory`

**请求体：**
```json
{
  "content": "用户喜欢 Python 编程",
  "metadata": {
    "type": "preference",
    "user_id": "user-1"
  }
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
```json
{
  "documents": [
    {
      "id": "doc-1",
      "content": "Python 是一种高级编程语言...",
      "metadata": {"source": "wiki"}
    }
  ]
}
```

### 5.2 检索文档

**POST** `/api/rag/search`

**请求体：**
```json
{
  "query": "什么是 Python？",
  "top_k": 5,
  "rewrite": true,
  "rerank": true
}
```

**响应：**
```json
{
  "query": "什么是 Python？",
  "rewritten_query": "Python 编程语言介绍",
  "contexts": [
    "Python 是一种高级编程语言..."
  ],
  "results": [
    {
      "id": "doc-1",
      "text": "Python 是一种高级编程语言...",
      "score": 0.95,
      "metadata": {"source": "wiki"}
    }
  ]
}
```

## 6. 多智能体编排 API

### 6.1 创建编排任务

**POST** `/api/orchestration/run`

**请求体：**
```json
{
  "mode": "parallel",
  "agents": [
    {"name": "researcher", "role": "researcher"},
    {"name": "coder", "role": "coder"},
    {"name": "writer", "role": "writer"}
  ],
  "message": "请分析人工智能的影响",
  "config": {
    "max_concurrent": 3
  }
}
```

**响应：**
```json
{
  "mode": "parallel",
  "final_answer": "## researcher\n...\n\n## coder\n...",
  "agent_results": {
    "researcher": {"reply": "...", "error": null},
    "coder": {"reply": "...", "error": null}
  },
  "errors": [],
  "metadata": {"agent_count": 3}
}
```

## 7. 评估 API

### 7.1 运行评估

**POST** `/api/eval/run`

**请求体：**
```json
{
  "dataset_name": "example",
  "dataset_version": "1.0.0",
  "scorer_type": "rule",
  "max_concurrent": 4,
  "limit": 10
}
```

**响应：**
```json
{
  "dataset_name": "example",
  "total_samples": 10,
  "completed_samples": 10,
  "failed_samples": 0,
  "metrics": {
    "accuracy": 0.9,
    "tool_call_success_rate": 1.0,
    "avg_steps": 2.5,
    "avg_latency": 3.2,
    "avg_tokens": 500,
    "avg_cost": 0.005,
    "error_rate": 0.0
  },
  "duration": 32.5
}
```

## 8. 健康检查 API

### 8.1 存活检查

**GET** `/healthz`

**响应：**
```json
{
  "status": "healthy",
  "checks": {
    "process": {"status": "healthy"}
  },
  "version": "1.0.0",
  "timestamp": 1704067200.0
}
```

### 8.2 就绪检查

**GET** `/readyz`

**响应：**
```json
{
  "status": "healthy",
  "checks": {
    "redis": {"status": "ready"},
    "vector_store": {"status": "ready"},
    "uptime": {"status": "ready", "uptime_seconds": 3600}
  },
  "version": "1.0.0"
}
```

## 9. 指标 API

### 9.1 Prometheus 指标

**GET** `/metrics`

返回 Prometheus 格式的指标数据。

**主要指标：**
- `synapse_agent_requests_total`：请求总量
- `synapse_agent_request_duration_seconds`：请求延迟
- `synapse_agent_errors_total`：错误数
- `synapse_agent_llm_calls_total`：LLM 调用数
- `synapse_agent_tokens_total`：Token 消耗
- `synapse_agent_cost_estimate_total`：成本估算
- `synapse_agent_tool_calls_total`：工具调用数
- `synapse_agent_active_sessions`：活跃会话数

## 10. 日志 API

### 10.1 获取运行日志

**GET** `/api/logs?limit=100&offset=0`

**响应：**
```json
{
  "entries": [
    {
      "ts": 1704067200.0,
      "text": "请求处理完成",
      "level": "info",
      "seq": 1,
      "f": {"thread_id": "session-1"}
    }
  ],
  "total": 1000,
  "offset": 0,
  "limit": 100
}
```

## 11. 图执行 API

### 11.1 获取图定义

**GET** `/api/graph`

### 11.2 导出图

**GET** `/api/graph/export?format=json`

## 12. 错误响应格式

所有 API 错误返回统一格式：

```json
{
  "error_code": "INVALID_ARGUMENT",
  "message": "缺少必填参数 thread_id",
  "category": "permanent",
  "retryable": false,
  "details": {
    "field": "thread_id",
    "reason": "required"
  },
  "trace_id": "abc123",
  "context": {
    "thread_id": null,
    "node_name": "api_handler"
  }
}
```

**错误码说明：**
| 错误码 | 类别 | 说明 |
|--------|------|------|
| NETWORK_ERROR | transient | 网络错误，可重试 |
| TIMEOUT_ERROR | transient | 超时，可重试 |
| RATE_LIMIT_ERROR | transient | 频率限制，可重试 |
| INVALID_ARGUMENT | permanent | 参数错误 |
| AUTHENTICATION_ERROR | permanent | 认证失败 |
| PERMISSION_DENIED | permanent | 权限不足 |
| NOT_FOUND | permanent | 资源不存在 |
| STATE_INCONSISTENT | state | 状态不一致 |
| INTERNAL_ERROR | unknown | 内部错误 |

## 13. 相关文档

- [快速上手](../quickstart.md)
- [架构详解](../architecture.md)
- [自定义工具](../how-to/custom-tools.md)
- [多智能体编排](../how-to/multi-agent.md)
- [RAG 集成](../how-to/rag-integration.md)
- [生产部署](../how-to/production-deployment.md)
