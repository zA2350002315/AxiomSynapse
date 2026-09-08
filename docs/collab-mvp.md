# 多智能体实时协作 MVP 技术方案

> 目标：3个月内实现"第一个真正实现实时协作的多智能体平台"
> 阶段：第1个月 MVP — 3人协作小组，验证核心体验

---

## 1. 核心体验定义

### 1.1 用户看到的场景

```
用户：帮我分析一下这个产品的市场机会

[Leader] 🟢 收到。分解为3个子任务，并行执行：
          1. @研究员 市场规模与趋势
          2. @分析师 竞品分析
          3. @调研员 用户痛点
          预计5分钟后汇总。

[研究员] 🟡 工作中...
[分析师] 🟡 工作中...
[调研员] 🟡 工作中...

[研究员] 🟢 完成。市场规模约500亿，年增长20%。
          发现趋势：Z世代用户占比从15%升到35%。
          @调研员 你那边有没有Z世代的反馈？

[分析师] 🟢 完成。主要竞品3个，A占40%，B占30%，C占15%。
          机会点：差异化定位，主打Z世代。

[调研员] 🟢 完成。调研50个用户，Z世代反馈：
          "产品太老气"、"不够个性化"、"社交属性弱"。
          这和@分析师 说的"主打Z世代"完全吻合。

[Leader] 🟢 三方数据交叉验证。结论：市场机会在Z世代细分市场，
          差异化定位"年轻、个性、社交"。
          @写手 写报告，重点突出这个结论。
```

### 1.2 核心判断标准（5个缺一不可）

1. **不可替代性**：去掉任何一个Agent，任务无法完成
2. **真实交互**：Agent之间有@提及、质疑、补充，不是独白
3. **动态性**：任务分配是Leader动态分解的，不是预设流程
4. **共识机制**：意见不一致时有解决流程（第2个月实现）
5. **可见性**：协作过程对用户完全可见，用户可以随时介入

---

## 2. 系统架构

### 2.1 整体架构图

```
┌─────────────────────────────────────────────────────────┐
│                        前端 (React)                       │
│  ┌──────────────┐  ┌──────────────────────────────────┐  │
│  │  AgentList   │  │         CollabChat               │  │
│  │  (左侧栏)    │  │    (右侧对话流)                  │  │
│  │              │  │                                  │  │
│  │  🟢 Leader   │  │  [Leader] 消息...               │  │
│  │  🟡 研究员   │  │  [研究员] 消息...               │  │
│  │  🟢 分析师   │  │  [调研员] 消息...               │  │
│  │  ⚪ 调研员   │  │                                  │  │
│  └──────────────┘  └──────────────────────────────────┘  │
└──────────────────────────┬──────────────────────────────┘
                           │ WebSocket /api/collab/ws
                           ▼
┌─────────────────────────────────────────────────────────┐
│                   后端 (FastAPI + Python)                 │
│  ┌─────────────────────────────────────────────────────┐  │
│  │              CollaborationEngine (核心)              │  │
│  │                                                     │  │
│  │  ┌─────────────┐  ┌─────────────┐  ┌───────────┐ │  │
│  │  │ AgentPool   │  │ MessageRouter│  │  Leader   │ │  │
│  │  │ (Agent池)   │  │ (@提及解析)  │  │ (任务分配)│ │  │
│  │  └─────────────┘  └─────────────┘  └───────────┘ │  │
│  │                                                     │  │
│  │  ┌─────────────────────────────────────────────┐   │  │
│  │  │          SharedContext (共享上下文)           │   │  │
│  │  │  - 消息历史  - 任务状态  - 共享文档          │   │  │
│  │  └─────────────────────────────────────────────┘   │  │
│  └─────────────────────────────────────────────────────┘  │
│                                                           │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────────┐ │
│  │  LLM Router │  │ ToolRegistry│  │  SynapseGraph   │ │
│  │  (现有)      │  │  (现有)      │  │  (现有图引擎)   │ │
│  └─────────────┘  └─────────────┘  └─────────────────┘ │
└─────────────────────────────────────────────────────────┘
```

### 2.2 核心设计决策

| 决策 | 选择 | 理由 |
|---|---|---|
| Agent实现 | 复用现有 AgentWorker + SynapseGraph | 不重复造轮子，现有引擎已经支持工具调用/思考/流式 |
| 通信方式 | WebSocket 实时推送 | 协作需要实时性，SSE只能单向 |
| 共享上下文 | 内存中的 SharedContext 对象 | MVP阶段不需要持久化，简单快速 |
| @提及机制 | 简单正则匹配 + LLM辅助判断 | 先做规则匹配，后续加语义判断 |
| Leader分配 | Prompt模板驱动 | 不需要复杂调度器，让LLM自己分解任务 |
| 并行执行 | asyncio.gather | 子任务并行，Leader等待汇总 |

---

## 3. 模块设计

### 3.1 后端模块

```
app/collaboration/
├── __init__.py          # 导出 CollaborationEngine
├── engine.py            # 协作引擎核心（状态机、消息分发、生命周期）
├── agent_pool.py        # Agent池管理（创建/销毁/状态/负载）
├── message_router.py    # 消息路由（@提及解析、触发Agent响应）
├── leader.py            # Leader任务分配（任务分解、子任务派发、汇总）
├── shared_context.py    # 共享上下文（消息历史、任务状态、共享文档）
└── types.py             # 类型定义（AgentState、CollabMessage、Task等）

app/api_collaboration.py # API接口（REST + WebSocket）
```

### 3.2 前端模块

```
frontend/src/
├── components/collab/
│   ├── CollabChat.tsx       # 协作群聊主界面（布局+消息流+输入框）
│   ├── AgentList.tsx        # 左侧Agent列表（头像+名称+状态+当前任务）
│   ├── CollabMessage.tsx    # 协作消息气泡（Agent头像+名称+时间+内容）
│   └── TaskBoard.tsx        # 任务看板（可选，第2个月）
├── store/
│   └── collab.ts            # 协作状态管理（Zustand：消息/Agent状态/连接状态）
└── lib/
    └── collabApi.ts         # 协作API（WebSocket连接、消息发送、事件处理）
```

---

## 4. 核心数据结构

### 4.1 Agent 状态

```python
# app/collaboration/types.py
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any
import time
import uuid

class AgentState(str, Enum):
    IDLE = "idle"           # 空闲，等待任务
    THINKING = "thinking"   # 思考中（LLM调用中）
    WORKING = "working"     # 工作中（工具调用/任务执行）
    WAITING = "waiting"     # 等待其他Agent（被@后等待回应）
    COMPLETED = "completed" # 任务完成

@dataclass
class AgentRole:
    """Agent角色定义"""
    role_id: str           # 角色ID：leader/researcher/analyst/writer
    name: str              # 显示名称：Leader/研究员/分析师/写手
    avatar: str            # 头像emoji：👑/🔍/📊/✍️
    color: str             # 主题色：#e07aa0/#7c9eff/#1f9d61/#faad14
    system_prompt: str     # 角色系统提示词
    tools: List[str]       # 该角色可用的工具组

@dataclass
class AgentInstance:
    """Agent实例"""
    agent_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    role: AgentRole = None
    state: AgentState = AgentState.IDLE
    current_task: Optional[str] = None      # 当前任务描述
    current_task_id: Optional[str] = None
    thread_id: Optional[str] = None          # 对应的对话线程ID
    worker = None                             # AgentWorker实例（延迟初始化）
    last_active: float = field(default_factory=time.time)
    message_count: int = 0
```

### 4.2 协作消息

```python
@dataclass
class CollabMessage:
    """协作消息"""
    msg_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    session_id: str = ""                    # 协作会话ID
    sender_type: str = "agent"              # agent / user / system
    sender_id: str = ""                      # Agent ID 或 "user"
    sender_name: str = ""                    # 显示名称
    sender_avatar: str = ""                  # 头像
    sender_color: str = ""                   # 颜色
    content: str = ""                        # 消息内容
    mentions: List[str] = field(default_factory=list)  # @提及的Agent ID列表
    task_id: Optional[str] = None            # 关联的任务ID
    msg_type: str = "text"                   # text / task_assign / task_complete / system
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
```

### 4.3 任务

```python
class TaskState(str, Enum):
    PENDING = "pending"       # 待分配
    ASSIGNED = "assigned"     # 已分配，等待执行
    RUNNING = "running"       # 执行中
    COMPLETED = "completed"   # 已完成
    FAILED = "failed"         # 失败

@dataclass
class CollabTask:
    """协作任务"""
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    session_id: str = ""
    title: str = ""                         # 任务标题
    description: str = ""                   # 任务描述
    assignee_id: Optional[str] = None       # 分配给哪个Agent
    assignee_name: str = ""
    state: TaskState = TaskState.PENDING
    result: Optional[str] = None            # 任务结果
    parent_task_id: Optional[str] = None    # 父任务（Leader分解的子任务）
    dependencies: List[str] = field(default_factory=list)  # 依赖的任务ID
    created_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None
```

### 4.4 共享上下文

```python
@dataclass
class SharedContext:
    """协作会话的共享上下文"""
    session_id: str = ""
    title: str = ""                         # 会话标题
    user_request: str = ""                  # 用户原始请求
    messages: List[CollabMessage] = field(default_factory=list)  # 所有消息
    tasks: Dict[str, CollabTask] = field(default_factory=dict)    # 所有任务
    agents: Dict[str, AgentInstance] = field(default_factory=dict) # 所有Agent
    shared_doc: str = ""                    # 共享文档（第2个月实现）
    created_at: float = field(default_factory=time.time)
    status: str = "running"                 # running / completed / failed
```

---

## 5. 核心流程

### 5.1 会话创建流程

```
用户发送请求
    │
    ▼
POST /api/collab/sessions
    │
    ├─ 创建 SharedContext
    ├─ 创建 Leader Agent（自动）
    ├─ 根据任务复杂度，Leader 决定需要哪些角色
    │   （简单任务：Leader自己完成）
    │   （复杂任务：创建研究员/分析师/写手等）
    ├─ 初始化所有 Agent 的 AgentWorker
    └─ 返回 session_id + Agent列表
    │
    ▼
前端建立 WebSocket 连接 /api/collab/ws?session_id=xxx
    │
    └─ 接收实时消息推送
```

### 5.2 Leader 任务分配流程

```
Leader 收到用户请求
    │
    ▼
LLM 调用：任务分解
    Prompt: "你是项目Leader。请将以下任务分解为2-5个子任务，
             每个子任务分配给合适的角色（研究员/分析师/写手/调研员）。
             输出JSON格式：{tasks: [{title, description, assignee_role, dependencies}]}"
    │
    ▼
解析任务分解结果
    │
    ├─ 为每个子任务创建 CollabTask
    ├─ 检查对应角色的Agent是否存在，不存在则创建
    ├─ 发送 task_assign 消息到群聊（可见）
    └─ 并行启动所有无依赖的子任务
    │
    ▼
每个子任务的 Agent 独立执行
    │
    ├─ 发送 task_start 系统消息
    ├─ Agent 状态改为 WORKING
    ├─ Agent 执行任务（LLM + 工具调用）
    ├─ 执行过程中的思考/工具调用通过 trace 事件推送
    └─ 完成后发送 task_complete 消息 + 结果
    │
    ▼
Leader 等待所有子任务完成（asyncio.gather）
    │
    ├─ 汇总所有子任务结果
    ├─ 发送 summary 消息到群聊
    ├─ 如果需要进一步行动（如写报告），继续分配任务
    └─ 全部完成后，发送 final 消息，会话状态改为 completed
```

### 5.3 @提及响应流程

```
Agent A 发送消息，内容中包含 @AgentB
    │
    ▼
MessageRouter 解析消息
    │
    ├─ 正则匹配 @(\w+)
    ├─ 查找对应 Agent ID
    ├─ 记录到 message.mentions
    └─ 触发被@Agent的响应
    │
    ▼
Agent B 收到响应触发
    │
    ├─ 状态改为 THINKING
    ├─ 构建 Prompt：
    │   "你是{角色名}。{Agent A}在协作群聊中@了你，说：
    │    '{消息内容}'
    │    请根据你的角色和专业知识，给出回应。
    │    如果你没有增量信息，可以简短回应或不回应。"
    ├─ LLM 调用生成回应
    ├─ 如果回应非空，发送到群聊
    └─ 状态改回 IDLE
```

### 5.4 消息实时推送流程

```
后端产生消息（Agent发言/任务状态变化/系统通知）
    │
    ▼
CollaborationEngine.broadcast(message)
    │
    ├─ 写入 SharedContext.messages
    ├─ 更新 Agent 状态（如果是状态变化消息）
    ├─ 通过 WebSocket 推送到所有连接的客户端
    └─ 如果消息包含@提及，触发对应Agent响应
    │
    ▼
前端 WebSocket 收到消息
    │
    ├─ collab store 追加消息
    ├─ 更新 Agent 状态
    ├─ 消息列表自动滚动到底部
    └─ 如果是当前用户@的消息，高亮显示
```

---

## 6. API 接口设计

### 6.1 REST 接口

```
# 创建协作会话
POST /api/collab/sessions
Body: { "user_request": "帮我分析市场机会", "roles": ["leader", "researcher", "analyst"] }
Response: { "ok": true, "data": { "session_id": "xxx", "agents": [...], "messages": [] } }

# 获取会话详情
GET /api/collab/sessions/{session_id}
Response: { "ok": true, "data": { "session": {...}, "agents": [...], "messages": [...], "tasks": [...] } }

# 获取会话列表
GET /api/collab/sessions
Response: { "ok": true, "data": { "sessions": [...] } }

# 删除会话
DELETE /api/collab/sessions/{session_id}
Response: { "ok": true }

# 用户发送消息到协作群
POST /api/collab/sessions/{session_id}/messages
Body: { "content": "我觉得应该重点关注Z世代", "mentions": ["leader"] }
Response: { "ok": true, "data": { "message": {...} } }

# 停止协作
POST /api/collab/sessions/{session_id}/stop
Response: { "ok": true }
```

### 6.2 WebSocket 接口

```
连接：ws://127.0.0.1:8765/api/collab/ws?session_id=xxx

客户端 → 服务端消息：
{ "type": "user_message", "content": "...", "mentions": ["agent_id"] }
{ "type": "stop" }
{ "type": "ping" }

服务端 → 客户端消息：
{ "type": "message", "data": {CollabMessage} }
{ "type": "agent_state", "data": { "agent_id": "xxx", "state": "working", "current_task": "..." } }
{ "type": "task_update", "data": {CollabTask} }
{ "type": "session_status", "data": { "status": "completed" } }
{ "type": "connected", "data": { "session_id": "xxx" } }
{ "type": "pong" }
```

---

## 7. 前端状态管理

### 7.1 Zustand Store

```typescript
// frontend/src/store/collab.ts
interface CollabState {
  // 连接状态
  connected: boolean;
  sessionId: string | null;

  // 会话信息
  title: string;
  userRequest: string;
  status: "idle" | "running" | "completed" | "failed";

  // Agent列表
  agents: AgentInfo[];

  // 消息列表
  messages: CollabMessage[];

  // 任务列表
  tasks: CollabTask[];

  // 操作
  connect: (sessionId: string) => void;
  disconnect: () => void;
  sendMessage: (content: string, mentions?: string[]) => void;
  stop: () => void;
  createSession: (userRequest: string, roles?: string[]) => Promise<string>;
}
```

### 7.2 前端组件结构

```
CollabChat (主界面)
├── AgentList (左侧栏，200px)
│   ├── AgentCard (每个Agent的卡片)
│   │   ├── Avatar (头像+状态点)
│   │   ├── Name (名称)
│   │   ├── StateText (状态文字：工作中/思考中/空闲)
│   │   └── CurrentTask (当前任务，截断显示)
│   └── SessionInfo (会话信息：标题/状态/耗时)
│
├── MessageArea (右侧消息区，flex:1)
│   ├── MessageList (消息列表，自动滚动)
│   │   └── CollabMessage (每条消息)
│   │       ├── MessageHeader (头像+名称+时间)
│   │       ├── MessageContent (Markdown渲染)
│   │       └── MessageMentions (@提及高亮)
│   └── MessageInput (底部输入框)
│       ├── TextArea (多行输入)
│       ├── MentionList (@提及下拉列表)
│       └── SendButton (发送按钮)
│
└── StatusBar (底部状态栏，可选)
    ├── AgentCount (Agent数量)
    ├── RunningTasks (运行中任务数)
    ├── ElapsedTime (已用时间)
    └── StopButton (停止按钮)
```

---

## 8. 角色定义（预置5个角色）

### 8.1 Leader（项目管理者）

```
名称：Leader
头像：👑
颜色：#e07aa0（粉色）
职责：
- 接收用户请求，分解为子任务
- 分配子任务给合适的角色
- 监控任务进度，协调Agent之间的协作
- 汇总子任务结果，形成最终结论
- 决定是否需要进一步行动

系统提示词要点：
- 你是项目Leader，负责协调多个Agent协作完成复杂任务
- 接到任务后，先分解为2-5个子任务，每个子任务有明确的目标和交付物
- 根据子任务性质，分配给合适的角色（研究员/分析师/写手/调研员）
- 子任务可以并行执行，也可以有依赖关系
- 所有子任务完成后，汇总结果，给出最终结论
- 如果发现信息不足，可以继续分配任务补充
- 发言要简洁，重点突出，不要重复其他Agent已经说过的内容
```

### 8.2 Researcher（研究员）

```
名称：研究员
头像：🔍
颜色：#7c9eff（蓝色）
职责：
- 搜集市场数据、行业趋势、竞品信息
- 使用搜索工具、网页抓取工具获取信息
- 整理数据，给出数据驱动的分析

可用工具：tavily_search, http_get, filesystem
```

### 8.3 Analyst（分析师）

```
名称：分析师
头像：📊
颜色：#1f9d61（绿色）
职责：
- 分析数据，发现趋势和规律
- 对比竞品，找出差异化机会
- 给出战略建议和决策支持

可用工具：code_exec, db_query, filesystem
```

### 8.4 Writer（写手）

```
名称：写手
头像：✍️
颜色：#faad14（橙色）
职责：
- 将分析结果写成结构化的报告/文档
- 优化文案，提升可读性
- 生成最终交付物

可用工具：filesystem, edit_file
```

### 8.5 Surveyor（调研员）

```
名称：调研员
头像：👥
颜色：#a78bfa（紫色）
职责：
- 设计调研问卷，收集用户反馈
- 分析用户痛点和需求
- 给出用户画像和需求洞察

可用工具：tavily_search, http_get, code_exec
```

---

## 9. 实施计划

### 第1周：基础框架

- [ ] 创建 app/collaboration/ 模块结构
- [ ] 实现 types.py（数据结构）
- [ ] 实现 shared_context.py（共享上下文）
- [ ] 实现 agent_pool.py（Agent池管理）
- [ ] 前端创建 store/collab.ts 和 lib/collabApi.ts

### 第2周：核心引擎

- [ ] 实现 engine.py（协作引擎核心：状态机、消息分发、生命周期）
- [ ] 实现 message_router.py（@提及解析、触发Agent响应）
- [ ] 实现 leader.py（任务分解、子任务派发、汇总）
- [ ] 实现 api_collaboration.py（REST + WebSocket接口）
- [ ] 在 fastapi_server.py 注册路由

### 第3周：前端界面

- [ ] 实现 CollabChat.tsx（主界面布局）
- [ ] 实现 AgentList.tsx（左侧Agent列表）
- [ ] 实现 CollabMessage.tsx（消息气泡）
- [ ] 实现 MessageInput（输入框 + @提及）
- [ ] WebSocket 连接和事件处理
- [ ] 在主界面加入口（侧边栏按钮或命令面板）

### 第4周：集成测试与优化

- [ ] 端到端测试：创建会话 → Leader分配任务 → Agent并行执行 → 汇总结果
- [ ] @提及响应测试
- [ ] 实时性测试（消息延迟 < 500ms）
- [ ] 错误处理：Agent失败、LLM超时、网络断开
- [ ] 性能优化：长消息渲染、大量Agent时的性能
- [ ] UX优化：空状态、加载状态、错误提示
- [ ] 文档：使用说明、API文档、角色定制指南

---

## 10. 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| LLM任务分解质量不稳定 | 子任务不合理，协作效率低 | 提供few-shot示例，限制输出格式，失败时回退到单Agent模式 |
| Agent乱插嘴（没有增量信息也发言） | 对话冗余，用户体验差 | 加"发言验收门"：Prompt强调"没有增量信息就不回应"，后续加语义判断过滤 |
| 并行执行时token消耗大 | 成本高 | 限制并行Agent数量（最多5个），子任务用小模型，汇总用大模型 |
| 协作过程用户看不懂 | 用户流失 | 加任务看板、状态指示器、进度条，关键节点高亮 |
| WebSocket连接不稳定 | 消息丢失 | 加重连机制、消息序列号、断线重连后补拉历史消息 |

---

## 11. 成功指标

### 功能指标
- [ ] 支持至少3个Agent实时协作
- [ ] Leader能自动分解任务并分配
- [ ] Agent能响应@提及
- [ ] 子任务能并行执行
- [ ] 协作过程实时可见（消息延迟 < 500ms）
- [ ] 用户能随时介入（发消息、@Agent、停止）

### 体验指标
- [ ] 用户能看懂协作过程（不需要解释）
- [ ] 协作结果质量不低于单Agent（用户评分 ≥ 单Agent）
- [ ] 协作效率高于单Agent（复杂任务耗时减少 ≥ 30%）
- [ ] Agent发言有增量信息（冗余发言率 < 20%）

### 技术指标
- [ ] 端到端延迟 < 1s（从Agent发言到用户看到）
- [ ] 支持5个Agent同时工作不卡顿
- [ ] 会话历史可回放
- [ ] 错误率 < 5%

---

*文档版本：v1.0 | 创建日期：2026-09-07 | 状态：待实施*
