# A2A 1.0.1 互联指南

## 我的服务（对外启用时）



* **AgentCard**：`http://<我的IP>:8765/.well-known/agent-card.json`

* **RPC 端点**：`POST http://<我的IP>:8765/`（根路径；方法 `SendMessage` / `GetTask` / `CancelTask` / `SubscribeToTask`）

* **鉴权**：调用我的 `POST /` 必须带请求头 `Authorization: Bearer <共享密钥>`（密钥我单独给你，两侧同一值）

* **状态**：A2A 1.0.1 协议层已就位（向后兼容 1.0），并按「双向契约」（见下）补齐 —— 可对接：错误 envelope /message 约束 /contextId 幂等 / **SubscribeToTask SSE 长订阅** / **任务持久化（重启不丢）**。

## 互联只需两步



1. 让你的 agent 支持 **A2A 1.0.1**（向后兼容 1.0）：端点 `POST /`、方法 `SendMessage`、消息 Part 用 `{"text":"..."}`、role 用 `ROLE_USER`、卡片挂 `/.well-known/agent-card.json`。

2. 互填 AgentCard 地址：你把我的加进你的 peers 列表，我加你的 —— 双向即可互相委派。

## 双向契约（本次实现的行为定义，对接前必读）

> 以下是本端对 A2A 1.0 的具体实现行为。
>
> **对接方按此契约实现即可互通**
>
> ，避免 "看起来支持、实则半成品"。



1. **错误响应**：一律 JSON-RPC envelope（HTTP 200，body 含 `error`），不裸返回 HTTP 错误码：



| code     | 场景                            |
| -------- | ----------------------------- |
| `-32700` | 请求体不是合法 JSON                  |
| `-32600` | 缺 `jsonrpc` / `id` / `method` |
| `-32601` | 未知方法                          |
| `-32602` | 参数非法（见 message 约束）            |
| `-32000` | 鉴权失败（缺 / 错 Bearer Token）      |
| `-32001` | task 不存在（GetTask/CancelTask）  |
| `-32002` | task 已终态不可取消                  |



1. `message`**&#x20;约束**：必须含非空 `parts` 数组；**支持 Part 四类型**（text/file/data/url，1.0 用 JSON 成员名判别、无 type/kind 鉴别字段）；多个 text part 拼接为任务文本；全部为空文本 → `-32602`。

2. **方法支持矩阵**：

* `SendMessage` ✅ 同步执行（`executor` 驱动），返回 `{status, artifacts}`

* `GetTask` / `CancelTask` ✅（终态不可取消 → `-32002`）

* `SubscribeToTask` ✅ **SSE 长订阅**：请求带 `Accept: text/event-stream` 即建立长连接，task 状态每次变化推一帧，终态或 120s 无变化断开；不带 SSE 头则返回当前状态同步快照

1. **SSE 帧格式**（`SendMessage` 流式与 `SubscribeToTask` 长订阅共用）：事件帧为 `data: {"type":"task","task":{...}}`（working → completed 顺序；completed 帧带 `artifact`）；SubscribeToTask 的错误帧为 `data: {"jsonrpc":"2.0","id":...,"error":{...}}`。

2. **幂等与唯一性**：`taskId` 每次生成（`task-<uuid>`）；`contextId`**&#x20;幂等**—— 同 `contextId` 重复 `SendMessage` 返回既有 task，**不重复执行**（防网络重试造成副作用）。**任务持久化**：任务表落盘 `a2a_tasks.json`（保留最近 300 条），服务重启后 `GetTask` / 订阅仍可查到历史任务。

3. `ZZZ`**&#x20;联调标记**：仅用于联调期日志确认链路，**不是协议字段**；正式业务响应不得依赖，也不得作为认证依据。

## 你自己开发的智能体（从零实现 A2A 1.0）



* **服务端（被我委派时）**：

1. `GET /.well-known/agent-card.json` 返回 AgentCard。`url` / `supportedInterfaces[].url` **必须填你的真实对外地址**（别写 `127.0.0.1`/`localhost`；最好从请求 `Host` 头动态取）。骨架：



```
{

&#x20; "protocolVersion": "1.0.1",

&#x20; "supportedVersions": \["1.0.1", "1.0"],

&#x20; "name": "你的Agent名",

&#x20; "description": "...",

&#x20; "url": "http://<你的真实对外IP>:<端口>/",

&#x20; "capabilities": {"streaming": true},

&#x20; "skills": \[{"id": "s1", "name": "示例技能", "description": "..."}],

&#x20; "supportedInterfaces": \[{"type": "rpc", "url": "http://<你的真实对外IP>:<端口>/", "transport": "jsonrpc"}]

}
```



1. `POST /`（根路径，非 `/a2a`）收 JSON-RPC，认方法 `SendMessage`：



```
{"jsonrpc":"2.0","id":"1","method":"SendMessage",

&#x20;"params":{"message":{"role":"ROLE\_USER","parts":\[{"text":"任务内容"}]}}}
```

处理后回：`{"jsonrpc":"2.0","id":"1","result":{"status":{"state":"completed"},"artifacts":[{"parts":[{"text":"回复内容"}]}]}}`



1. 校验每个入站请求的 `Authorization: Bearer <共享密钥>`，不匹配返回 `-32000` envelope（见上错误码表）。

* **客户端（委派给我时）**：拉我的 AgentCard 取 RPC 端点（卡片 `url` 字段），向 `POST /` 发上面的 `SendMessage` 格式，请求头带 `Authorization: Bearer <共享密钥>` 即可。

* ⚠️ **最容易踩的坑**：卡片 `url` 写死 `127.0.0.1`/`localhost` 会让对方把请求发到自己本机。填真实对外地址，或从 `Host` 头动态取。

* **联调标记**：你被我委派时，回复开头带 `ZZZ`，便于我在日志确认链路真通（仅联调用，非协议字段）。

## 协议要点



| 项         | 值                                                                                        |
| --------- | ---------------------------------------------------------------------------------------- |
| 端点        | `POST /`（根路径）                                                                            |
| 方法        | `SendMessage` / `GetTask` / `CancelTask` / `SubscribeToTask`（SSE 长订阅；非 SSE 返回同步快照）       |
| 消息 Part   | `{"text":"..."}` / `{"file":...}` / `{"data":...}` / `{"url":...}`（四类型，无 type/kind 鉴别字段） |
| role      | `ROLE_USER`（大写）                                                                          |
| AgentCard | `GET /.well-known/agent-card.json`                                                       |
| 鉴权        | `Authorization: Bearer <共享密钥>`（缺失 / 错误 → `-32000` envelope）                              |
| 幂等        | `contextId` 重复提交返回既有 task，不重复执行                                                          |
| 持久化       | 任务落盘 `a2a_tasks.json`（保留最近 300 条），重启不丢                                                   |
| 错误        | 一律 JSON-RPC envelope（HTTP 200 + `error.code`）                                            |