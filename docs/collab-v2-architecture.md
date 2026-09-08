# 完整体多智能体协作系统 技术方案

## 1. 概述

### 1.1 目标

构建真正的"完整体"多智能体协作系统，每个 Agent 是独立、完整的智能体，通过消息总线通信，自主决策何时发言、做什么、用什么工具。

### 1.2 与当前实现的区别

| 维度 | 当前实现（任务编排） | 完整体（自主协作） |
|---|---|---|
| 架构 | Leader 中心化分配任务 | 去中心化，Agent 自主决策 |
| 上下文 | 每个 Agent 独立，靠黑板同步 | 每个 Agent 独立记忆，通过消息传递 |
| 发言 | 被动等任务分配 | 主动判断是否该发言 |
| 分工 | Leader 一次性分配 | 对话中动态协商 |
| 工具 | 共用主 Agent 工具 | 每个 Agent 可配置独立工具集 |
| 人类 | 只能启动/停止 | 随时插话、@、打断 |

### 1.3 设计原则

1. **Agent 自主性**：每个 Agent 自主决策，不依赖中心化调度
2. **消息驱动**：所有交互通过消息总线，Agent 之间不直接调用
3. **记忆独立**：每个 Agent 维护自己的记忆，不共享上下文
4. **可观测性**：Agent 的思考、工具调用、决策过程对用户可见
5. **人类可介入**：人类可以随时插话、打断、引导

---

## 2. 系统架构

### 2.1 整体架构

```
┌─────────────────────────────────────────────────────────┐
│                      前端 (React)                         │
│  ┌──────────────┐  ┌──────────────────────────────────┐ │
│  │  Agent Roster │  │        Group Chat View           │ │
│  │  (Agent列表)  │  │      (群聊消息区)                │ │
│  └──────────────┘  └──────────────────────────────────┘ │
│  ┌──────────────────────────────────────────────────────┐│
│  │              Input Area (输入框 + @提及)              ││
│  └──────────────────────────────────────────────────────┘│
└─────────────────────────────────────────────────────────┘
                          │ WebSocket
                          ▼
┌─────────────────────────────────────────────────────────┐
│                    后端 (FastAPI)                         │
│  ┌──────────────────────────────────────────────────────┐│
│  │              Collaboration Session (协作会话)          ││
│  │  ┌────────────┐  ┌─────────────┐  ┌──────────────┐ ││
│  │  │ MessageBus │  │ SpeechSched │  │  Agent Pool  │ ││
│  │  │ (消息总线)  │  │ (发言调度器) │  │  (Agent池)   │ ││
│  │  └────────────┘  └─────────────┘  └──────────────┘ ││
│  └──────────────────────────────────────────────────────┘│
│  ┌──────────────────────────────────────────────────────┐│
│  │              Agent Instances (Agent 实例)              ││
│  │  ┌─────────┐ ┌─────────┐ ┌─────────┐ ┌─────────┐  ││
│  │  │ Leader  │ │Researcher│ │Analyst  │ │ Writer  │  ││
│  │  │ 独立记忆 │ │ 独立记忆 │ │ 独立记忆 │ │ 独立记忆 │  ││
│  │  │ 独立工具 │ │ 独立工具 │ │ 独立工具 │ │ 独立工具 │  ││
│  │  └─────────┘ └─────────┘ └─────────┘ └─────────┘  ││
│  └──────────────────────────────────────────────────────┘│
└─────────────────────────────────────────────────────────┘
```

### 2.2 核心组件

| 组件 | 职责 |
|---|---|
| **CollaborationSession** | 协作会话，管理消息总线、发言调度器、Agent池 |
| **MessageBus** | 消息总线，负责消息的接收、广播、持久化 |
| **SpeechScheduler** | 发言调度器，决定哪个 Agent 在什么时候发言 |
| **AgentPool** | Agent 池，管理所有 Agent 实例的生命周期 |
| **AgentInstance** | Agent 实例，每个 Agent 是独立的完整体 |
| **AgentMemory** | Agent 记忆，管理工作记忆、短期记忆、长期记忆 |

---

## 3. Agent 实例设计

### 3.1 AgentInstance 数据结构

```python
@dataclass
class AgentInstance:
    # 身份
    agent_id: str                    # Agent 唯一ID
    name: str                        # 显示名称
    avatar: str                      # 头像 emoji
    color: str                       # 主题色
    role: str                        # 角色ID (leader/researcher/analyst/writer)
    personality: str                 # 性格描述

    # 状态
    state: AgentState = AgentState.IDLE  # idle/thinking/typing/working/waiting
    current_action: Optional[str] = None  # 当前正在做什么（显示给用户）

    # 记忆
    memory: AgentMemory              # Agent 独立记忆

    # 工具
    available_tools: List[str]       # 可用工具名称列表
    tool_call_history: List[ToolCall]  # 工具调用历史

    # LLM 配置
    model: str = "default"           # 使用的模型（default表示用全局默认）
    temperature: float = 0.7         # 温度
    max_tokens: int = 2048           # 最大 token 数
    system_prompt: str                # 系统提示词

    # 发言控制
    last_speech_time: float = 0      # 上次发言时间
    speech_cooldown: float = 3.0     # 发言冷却时间（秒）
    speech_count: int = 0             # 本次会话发言次数
    max_speeches: int = 50           # 最大发言次数（防止无限循环）

    # 元数据
    created_at: float = field(default_factory=time.time)
    last_active_at: float = field(default_factory=time.time)
```

### 3.2 AgentState 状态机

```
IDLE (空闲)
  │
  ├─ 收到消息，决定发言 → THINKING (思考中)
  │     │
  │     ├─ 决定调用工具 → WORKING (调用工具中)
  │     │     │
  │     │     └─ 工具返回 → THINKING (继续思考)
  │     │
  │     └─ 决定发言 → TYPING (输入中/生成回复中)
  │           │
  │           └─ 发言完成 → IDLE (回到空闲)
  │
  └─ 等待其他 Agent 响应 → WAITING (等待中)
        │
        └─ 收到相关消息 → THINKING (继续思考)
```

### 3.3 AgentMemory 记忆设计

```python
@dataclass
class AgentMemory:
    # 工作记忆（当前对话上下文，直接传给 LLM）
    working_memory: List[Dict] = field(default_factory=list)
    working_memory_limit: int = 20  # 工作记忆最大消息数

    # 短期记忆（本次会话所有消息，用于回溯）
    short_term_memory: List[Dict] = field(default_factory=list)

    # 长期记忆（跨会话持久化，向量检索）
    long_term_memory: List[Dict] = field(default_factory=list)

    # 摘要记忆（旧消息压缩后的摘要）
    summary_memory: str = ""

    # 关键信息提取（Agent 认为重要的信息点）
    key_facts: List[str] = field(default_factory=list)

    def add_message(self, message: Dict):
        """添加消息到记忆"""
        self.short_term_memory.append(message)

        # 如果工作记忆未满，直接添加
        if len(self.working_memory) < self.working_memory_limit:
            self.working_memory.append(message)
        else:
            # 工作记忆已满，压缩旧消息
            self._compress_working_memory()
            self.working_memory.append(message)

    def _compress_working_memory(self):
        """压缩工作记忆：把旧消息压缩成摘要"""
        # 取前一半消息，生成摘要
        old_messages = self.working_memory[:len(self.working_memory)//2]
        summary = self._generate_summary(old_messages)
        self.summary_memory += "\n" + summary

        # 保留后一半消息 + 摘要
        self.working_memory = [
            {"role": "system", "content": f"[历史摘要] {self.summary_memory}"},
            *self.working_memory[len(self.working_memory)//2:]
        ]

    def _generate_summary(self, messages: List[Dict]) -> str:
        """生成消息摘要（调用 LLM）"""
        # TODO: 实现摘要生成
        pass

    def get_context(self) -> List[Dict]:
        """获取当前上下文（传给 LLM）"""
        return self.working_memory

    def retrieve_long_term(self, query: str, top_k: int = 3) -> List[Dict]:
        """从长期记忆检索相关信息"""
        # TODO: 实现向量检索
        return []
```

### 3.4 Agent 决策逻辑

每个 Agent 收到消息后，独立决策：

```
收到新消息
    ↓
1. 过滤：这个消息跟我有关吗？
   - 被 @了吗？
   - 提到我的角色/领域了吗？
   - 是对我发言的回复吗？
    ↓
2. 理解：消息的内容是什么？
   - 更新记忆
   - 提取关键信息
    ↓
3. 决策：我需要响应吗？
   - 我有增量信息吗？
   - 现在该我说吗？（冷却时间、轮次）
   - 其他 Agent 已经说得够好了吗？
    ↓
4. 如果需要响应：
   - 思考要怎么回复（调用 LLM）
   - 是否需要调用工具？
   - 生成回复
   - 申请发言锁
   - 发言
    ↓
5. 如果不需要响应：
   - 回到 IDLE 状态
   - 继续监听新消息
```

---

## 4. 消息总线设计

### 4.1 MessageBus 数据结构

```python
class MessageBus:
    """消息总线：负责消息的接收、广播、持久化"""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.messages: List[CollabMessage] = []          # 所有消息
        self.subscribers: Set[Callable] = set()           # 消息订阅者
        self.message_lock = asyncio.Lock()                 # 消息锁

    async def publish(self, message: CollabMessage) -> CollabMessage:
        """发布消息"""
        async with self.message_lock:
            self.messages.append(message)

        # 广播给所有订阅者
        for subscriber in self.subscribers:
            await subscriber(message)

        return message

    def subscribe(self, callback: Callable):
        """订阅消息"""
        self.subscribers.add(callback)

    def unsubscribe(self, callback: Callable):
        """取消订阅"""
        self.subscribers.discard(callback)

    def get_messages(self, limit: int = 50, offset: int = 0) -> List[CollabMessage]:
        """获取消息列表"""
        return self.messages[offset:offset+limit]

    def get_message_count(self) -> int:
        """获取消息总数"""
        return len(self.messages)
```

### 4.2 CollabMessage 消息结构

```python
@dataclass
class CollabMessage:
    # 基本信息
    msg_id: str                           # 消息唯一ID
    session_id: str                       # 会话ID
    timestamp: float                      # 时间戳

    # 发送者
    sender_type: str                      # "agent" / "human" / "system"
    sender_id: str                        # 发送者ID
    sender_name: str                      # 发送者名称
    sender_avatar: str                    # 发送者头像
    sender_color: str                     # 发送者颜色

    # 内容
    content: str                          # 消息内容
    msg_type: str                         # "text" / "tool_call" / "tool_result" / "system"

    # 元数据
    metadata: Dict = field(default_factory=dict)
    # tool_call: {tool_name, tool_args, tool_call_id}
    # tool_result: {tool_call_id, result, success}
    # reply_to: 回复的消息ID
    # mentions: [提及的Agent ID列表]

    # 状态
    status: str = "sent"                  # "sent" / "thinking" / "streaming" / "done"
```

---

## 5. 发言调度器设计

### 5.1 SpeechScheduler 设计

```python
class SpeechScheduler:
    """发言调度器：决定哪个 Agent 在什么时候发言"""

    def __init__(self):
        self.speech_lock = asyncio.Lock()          # 发言锁
        self.waiting_queue: List[SpeechRequest] = []  # 待发言队列
        self.current_speaker: Optional[str] = None    # 当前发言者
        self.max_concurrent_speakers: int = 1         # 最大同时发言人数（群聊只能一个人说）

    async def request_speech(self, agent_id: str, priority: int = 0) -> bool:
        """申请发言
        priority: 优先级，数字越大优先级越高
        - 被@: 10
        - 直接相关: 5
        - 有增量信息: 3
        - 想补充: 1
        """
        request = SpeechRequest(
            agent_id=agent_id,
            priority=priority,
            request_time=time.time()
        )
        self.waiting_queue.append(request)
        # 按优先级排序
        self.waiting_queue.sort(key=lambda x: (-x.priority, x.request_time))
        return True

    async def acquire_speech_lock(self, agent_id: str) -> bool:
        """获取发言锁"""
        # 检查是否在待发言队列的最前面
        if not self.waiting_queue or self.waiting_queue[0].agent_id != agent_id:
            return False

        # 获取锁
        acquired = await self.speech_lock.acquire()
        if acquired:
            self.current_speaker = agent_id
            # 从队列中移除
            self.waiting_queue.pop(0)
            return True
        return False

    async def release_speech_lock(self, agent_id: str):
        """释放发言锁"""
        if self.current_speaker == agent_id:
            self.current_speaker = None
            self.speech_lock.release()

    def get_waiting_count(self) -> int:
        """获取待发言人数"""
        return len(self.waiting_queue)
```

### 5.2 发言优先级

| 优先级 | 场景 | 说明 |
|---|---|---|
| 10 | 被 @ 直接提及 | 必须响应 |
| 8 | 被回复 | 别人回复了你的发言 |
| 5 | 直接相关 | 消息涉及你的领域/职责 |
| 3 | 有增量信息 | 你有别人没说过的信息 |
| 1 | 想补充 | 想补充说明或追问 |

### 5.3 终止条件

协作在以下条件之一满足时终止：

1. **静默终止**：连续 30 秒没有 Agent 想发言（所有 Agent 都认为任务完成）
2. **轮次终止**：达到最大发言轮次（默认 100 轮）
3. **人类终止**：人类主动说"停"或点击停止按钮
4. **任务完成判定**：Leader 明确说"任务完成"且没有其他 Agent 反对

---

## 6. 工具管理设计

### 6.1 每个 Agent 的独立工具集

```python
# 角色默认工具配置
ROLE_TOOLS = {
    "leader": [
        "all",  # Leader 可以用所有工具（协调用）
    ],
    "researcher": [
        "tavily_search",      # 搜索
        "web_fetch",           # 网页抓取
        "read_file",           # 读文件
        "list_directory",      # 列目录
    ],
    "analyst": [
        "code_exec",           # 代码执行
        "read_file",           # 读文件
        "list_directory",      # 列目录
        "tavily_search",       # 搜索（辅助）
    ],
    "writer": [
        "write_file",          # 写文件
        "edit_file",           # 编辑文件
        "read_file",           # 读文件
    ],
    "surveyor": [
        "tavily_search",       # 搜索
        "web_fetch",            # 网页抓取
    ],
}
```

### 6.2 工具调用流程

```
Agent 决定调用工具
    ↓
检查工具是否在可用工具集中
    ↓
执行工具（异步，不阻塞消息总线）
    ↓
工具结果返回给 Agent
    ↓
Agent 决定：
  - 继续调用其他工具
  - 把工具结果整理成发言
  - 只把关键结论分享到群聊
```

### 6.3 工具调用可视化

工具调用过程对用户可见：

```
🔍 研究员
🔧 正在调用工具: tavily_search
   参数: {"query": "FastAPI 性能优化"}
   ...
✅ 工具调用完成 (2.3s)
   结果摘要: 找到 5 篇相关文章...
```

---

## 7. 后端接口设计

### 7.1 REST 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/collab/v2/sessions` | 创建协作会话 |
| GET | `/api/collab/v2/sessions` | 列出会话 |
| GET | `/api/collab/v2/sessions/{id}` | 获取会话详情 |
| DELETE | `/api/collab/v2/sessions/{id}` | 删除会话 |
| POST | `/api/collab/v2/sessions/{id}/stop` | 停止协作 |
| POST | `/api/collab/v2/sessions/{id}/pause` | 暂停协作 |
| POST | `/api/collab/v2/sessions/{id}/resume` | 恢复协作 |
| GET | `/api/collab/v2/sessions/{id}/messages` | 获取消息列表 |
| GET | `/api/collab/v2/sessions/{id}/agents` | 获取 Agent 列表 |
| GET | `/api/collab/v2/sessions/{id}/agents/{agent_id}` | 获取 Agent 详情 |
| POST | `/api/collab/v2/sessions/{id}/agents/{agent_id}/interrupt` | 打断某个 Agent |

### 7.2 WebSocket 接口

```
WS /api/collab/v2/ws?session_id=xxx
```

**服务端推送事件**：

| 事件类型 | 说明 | 数据 |
|---|---|---|
| `message` | 新消息 | CollabMessage |
| `agent_state` | Agent 状态变化 | {agent_id, state, current_action} |
| `tool_call_start` | 工具调用开始 | {agent_id, tool_name, tool_args} |
| `tool_call_end` | 工具调用结束 | {agent_id, tool_name, result, success, duration} |
| `speaking` | Agent 开始发言 | {agent_id} |
| `speech_end` | Agent 发言结束 | {agent_id} |
| `session_state` | 会话状态变化 | {status, ...} |
| `connected` | 连接成功 | {session_id, conn_id} |

**客户端发送事件**：

| 事件类型 | 说明 | 数据 |
|---|---|---|
| `user_message` | 用户发消息 | {content, mentions} |
| `stop` | 停止协作 | {} |
| `pause` | 暂停协作 | {} |
| `resume` | 恢复协作 | {} |
| `interrupt` | 打断当前发言者 | {} |
| `ping` | 心跳 | {} |

---

## 8. 前端设计

### 8.1 整体布局

```
┌─────────────────────────────────────────────────────────┐
│  🤖 智能体协作群 (5人)        [暂停] [停止] [导出]      │
├──────────────┬──────────────────────────────────────────┤
│              │                                          │
│  👥 Agent列表 │          群聊消息区                      │
│              │                                          │
│  👑 Leader   │  👤 你                                   │
│  ● 在线       │  帮我分析一下这个项目                      │
│  💭 思考中    │                             14:30        │
│              │                                          │
│  🔍 研究员    │  👑 Leader (粉色气泡)                    │
│  ● 在线       │  这个项目需要从架构和性能两个角度分析。    │
│  🔧 调用工具中 │  @研究员 你先看看代码结构...             │
│              │                             14:30        │
│  📊 分析师    │                                          │
│  ● 在线       │  🔍 研究员 (蓝色气泡)                    │
│  💬 发言中    │  🔧 read_file(src/main.py) ✅ (2.3s)    │
│              │  我看了一下，这是 FastAPI + React 项目...  │
│  ✍️ 写手      │                             14:31        │
│  ● 在线       │                                          │
│  ⏳ 等待中    │  📊 分析师 (绿色气泡) 正在输入...         │
│              │                                          │
│  👤 你        │                                          │
│  ● 在线       │                                          │
├──────────────┴──────────────────────────────────────────┤
│  [输入框]  @[选择Agent]  输入消息...            [发送]   │
└─────────────────────────────────────────────────────────┘
```

### 8.2 核心组件

| 组件 | 职责 |
|---|---|
| `CollabRoom` | 群聊主界面，布局管理 |
| `AgentRoster` | Agent 列表（头像、名字、状态、当前动作） |
| `GroupMessageBubble` | 群聊消息气泡（按角色颜色区分） |
| `TypingIndicator` | 正在输入指示器 |
| `ToolCallCard` | 工具调用过程卡片 |
| `MentionPicker` | @提及选择器 |
| `CollabInputArea` | 协作输入框 |
| `CollabStatusBar` | 协作状态栏（暂停/停止/导出） |

### 8.3 Agent 状态显示

| 状态 | 显示 |
|---|---|
| IDLE | ● 在线（灰色圆点） |
| THINKING | 💭 思考中...（动画） |
| TYPING | 💬 发言中...（打字动画） |
| WORKING | 🔧 调用工具中: xxx |
| WAITING | ⏳ 等待中 |

---

## 9. 实现计划

### 阶段1：核心架构（后端）

- [ ] AgentInstance 类（身份、状态、配置）
- [ ] AgentMemory 类（工作记忆、短期记忆、添加消息）
- [ ] MessageBus 类（消息发布、订阅、持久化）
- [ ] SpeechScheduler 类（发言锁、优先级队列）
- [ ] CollaborationSession 类（会话管理、Agent 池）

### 阶段2：Agent 决策与工具（后端）

- [ ] Agent 发言决策逻辑（是否该发言、优先级）
- [ ] Agent 回复生成（调用 LLM）
- [ ] Agent 工具调用（独立工具集、执行、结果处理）
- [ ] 记忆压缩（工作记忆满时自动摘要）
- [ ] 终止条件判定（静默、轮次、人类）

### 阶段3：接口与持久化（后端）

- [ ] REST 接口（会话管理、消息、Agent）
- [ ] WebSocket 接口（实时消息流、状态推送）
- [ ] 人类介入（插话、@、打断、暂停/恢复）
- [ ] 会话持久化（保存/加载历史会话）
- [ ] 结果导出（Markdown）

### 阶段4：前端核心

- [ ] CollabRoom 主界面布局
- [ ] AgentRoster Agent 列表
- [ ] GroupMessageBubble 消息气泡
- [ ] CollabInputArea 输入框
- [ ] WebSocket 连接管理

### 阶段5：前端交互

- [ ] TypingIndicator 正在输入
- [ ] ToolCallCard 工具调用可视化
- [ ] MentionPicker @提及选择器
- [ ] 人类介入交互（打断、暂停/恢复）
- [ ] 协作状态栏

### 阶段6：联调与优化

- [ ] 端到端测试
- [ ] 性能优化（消息延迟、LLM 调用）
- [ ] 体验优化（动画、反馈、错误处理）
- [ ] Prompt 优化（Agent 角色、决策逻辑）

---

## 10. 风险与挑战

| 风险 | 说明 | 应对策略 |
|---|---|---|
| **成本高** | 每个 Agent 都调用 LLM，token 消耗大 | 限制最大发言轮次、优化 prompt、支持配置不同模型 |
| **无限循环** | Agent 之间可能无限对话 | 最大轮次限制、静默终止、人类可打断 |
| **上下文爆炸** | 每个 Agent 维护独立记忆，内存占用大 | 记忆压缩、工作记忆限制、长期记忆按需检索 |
| **发言冲突** | 多个 Agent 同时想发言 | 发言锁、优先级队列、冷却时间 |
| **工具冲突** | 多个 Agent 同时调用工具 | 工具调用隔离、结果只返回给调用者 |
| **效果不确定** | 多 Agent 协作可能不如单 Agent | 可配置 Agent 数量、支持切换单 Agent 模式 |

---

## 11. 与现有代码的关系

- 现有协作代码（`app/collaboration/`）是任务编排模式，作为 v1 保留
- 新的完整体协作作为 v2 实现，放在 `app/collaboration_v2/`
- 前端可以切换 v1/v2 模式，或逐步迁移到 v2
- 共享组件：LLM 调用、工具注册表、消息类型定义

---

## 12. 总结

完整体多智能体协作系统的核心是：

1. **每个 Agent 是独立完整体**：有身份、记忆、工具、决策能力
2. **消息驱动通信**：Agent 之间通过消息总线传递，不共享上下文
3. **自主发言决策**：每个 Agent 自己判断何时发言、说什么
4. **人类可随时介入**：插话、@、打断、暂停/恢复
5. **全过程可观测**：思考、工具调用、决策过程对用户可见

这是真正的多智能体系统，不是简单的任务编排。
