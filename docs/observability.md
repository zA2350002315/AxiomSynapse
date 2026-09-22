# AxiomSynapse 运维可观测性

本文说明生产环境的日志格式、Prometheus 指标与长会话内存上限配置。

## 1. 日志格式

统一入口：`app/logging_config.py`，由 `app/bootstrap.py` 在启动早期调用。

| 环境变量 | 取值 | 说明 |
| --- | --- | --- |
| `SA_LOG_FORMAT` | `text`（默认）/ `json` | 日志格式 |
| `SA_LOG_LEVEL` | `INFO`（默认）/ `DEBUG` / `WARNING` / `ERROR` | 日志级别 |

- **text**（开发默认）：`%(asctime)s [%(levelname)s] %(name)s: %(message)s`
- **json**（生产）：字段包含 `timestamp`、`level`、`logger`、`message`、`service`，
  以及关键路径上下文字段：
  - LLM 调用：`model`
  - 工具调用：`tool_name`、`session_id`
  - HTTP 请求：`request_id`

> 兼容旧配置：`SA_JSON_LOGGING=1` 仍可启用 JSON（与 `SA_LOG_FORMAT=json` 等效）。

## 2. Prometheus 指标

依赖 `prometheus_client`（已加入 `requirements.txt`）。端点：`GET /metrics`
（已在认证白名单，无需 Token）。用 `SA_ENABLE_METRICS=0` 关闭（返回 404）。

主要指标：

| 指标 | 类型 | 标签 | 说明 |
| --- | --- | --- | --- |
| `synapse_agent_requests_total` | Counter | endpoint, method, status | HTTP 请求量 |
| `synapse_agent_request_duration_seconds` | Histogram | endpoint, method | HTTP 延迟（0.01–60s） |
| `synapse_agent_llm_calls_total` | Counter | model, status | LLM 调用量 |
| `synapse_agent_llm_duration_seconds` | Histogram | model | LLM 延迟（0.1–60s） |
| `synapse_agent_tokens_total` | Counter | model, token_type | token 消耗 |
| `synapse_agent_tool_calls_total` | Counter | tool_name, status | 工具调用量 |
| `synapse_agent_tool_duration_seconds` | Histogram | tool_name | 工具延迟（0.01–30s） |
| `synapse_agent_active_sessions` | Gauge | — | 活跃会话数 |
| `synapse_agent_sessions_total` | Counter | — | 累计创建会话数 |
| `synapse_agent_messages_total` | Counter | role | 累计消息数 |
| `synapse_agent_agent_errors_total` | Counter | type | Agent 错误数 |
| `synapse_agent_errors_total` | Counter | endpoint, error_type | HTTP 错误数 |

`deploy/prometheus.yml` 已含采集配置示例，可直接引用。

## 3. 长会话内存上限（防 OOM）

入口：`app/agent_engine/message_manager.py`，每轮用户消息后自动检查。

| 环境变量 | 默认 | 说明 |
| --- | --- | --- |
| `SA_MAX_MESSAGES` | `200` | 消息条数硬上限，超出直接裁剪 |
| `SA_SUMMARY_THRESHOLD` | `150` | 触发自动摘要的阈值 |
| `SA_AUTO_SUMMARY` | `1` | 自动摘要开关（`0` 关闭，仅硬裁剪） |

行为：

- 条数 ≤ 阈值：不处理。
- 阈值 < 条数 ≤ 硬上限：把最早一批非系统消息用当前模型压成一条
  `[会话摘要] ` 开头的 system 消息；LLM 失败时降级为纯文本拼接，不崩溃。
- 条数 > 硬上限：保留全部系统提示 + 最近消息，记录裁剪日志。
- 系统提示（非摘要）始终保留；摘要 LLM 调用期间置位防递归标记。
