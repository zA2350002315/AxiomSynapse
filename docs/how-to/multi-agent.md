# 多智能体指南

> **统一入口，两种模式：**
> - **实时协作（V2）**：卡片弹出房间，Leader/研究员/分析师/写手四角色并行分工，按角色收窄工具集，WebSocket 实时推送。详见 [collab-v2-architecture.md](../collab-v2-architecture.md)
> - **预定义编排**：Sequential/Parallel/Debate/Vote/Hierarchical 五种模式，适合确定性工作流。本文档主要介绍此模式。
>
> A2A 远程互联独立保留，详见 [A2A-互联指南.md](../A2A-互联指南.md)。

## 1. 概述

AxiomSynapse 提供强大的多智能体编排能力，支持多种编排模式：
- **顺序编排**（Sequential）：A→B→C 顺序执行
- **并行编排**（Parallel）：A/B/C 并行执行，结果汇聚
- **辩论编排**（Debate）：A/B 辩论，裁判裁决
- **投票编排**（Vote）：A/B/C 投票，多数决
- **层级编排**（Hierarchical）：Manager→Worker 层级管理

## 2. 角色智能体（RoleAgent）

### 2.1 创建角色

```python
from app.orchestration import AgentRole, RoleAgent

# 定义角色
researcher_role = AgentRole(
    name="researcher",
    description="研究专家：擅长信息检索、分析和总结",
    system_prompt="你是一个研究专家，擅长信息检索、分析和总结。",
    tools=["web_fetch", "tavily_search", "http_get"],
    model="ark/glm-5.3-flash",
    temperature=0.3,
)

# 创建角色智能体（包装本地 ToolAgent）
from app.agent_engine import ToolAgent
local_agent = ToolAgent()
researcher = RoleAgent(researcher_role, agent=local_agent)
```

### 2.2 使用预定义角色

```python
from app.orchestration import create_role_agent, PREDEFINED_ROLES

# 查看预定义角色
print(list(PREDEFINED_ROLES.keys()))
# ['researcher', 'coder', 'critic', 'writer', 'planner']

# 创建预定义角色
coder = create_role_agent("coder", agent=local_agent)
critic = create_role_agent("critic", agent=local_agent)
```

### 2.3 远程 Agent（A2A 协议）

```python
from app.orchestration import RoleAgent, AgentRole

# 创建远程 Agent（通过 A2A 协议）
remote_role = AgentRole(name="remote_agent", description="远程智能体")
remote_agent = RoleAgent(
    remote_role,
    a2a_url="http://remote-agent:8765/",
)

# 运行远程 Agent
result = await remote_agent.run("请帮我处理这个任务")
```

## 3. 编排模式

### 3.1 顺序编排

```python
from app.orchestration import SequentialOrchestrator

# 创建编排器
orch = SequentialOrchestrator([
    researcher,  # 第一步：研究
    coder,       # 第二步：编码
    critic,      # 第三步：评审
])

# 执行编排
result = await orch.run("请研究并实现一个快速排序算法")

print("最终答案:", result.final_answer)
print("各 Agent 结果:", result.agent_results)
```

**特点：**
- 每个 Agent 的输出作为下一个 Agent 的输入
- 适合流水线式的任务处理
- 某个 Agent 失败会停止后续执行

### 3.2 并行编排

```python
from app.orchestration import ParallelOrchestrator

# 自定义结果聚合函数
def my_aggregator(results):
    parts = []
    for name, result in results.items():
        parts.append(f"## {name}\n{result.get('reply', '')}")
    return "\n\n".join(parts)

# 创建编排器
orch = ParallelOrchestrator(
    [researcher, coder, writer],
    aggregator=my_aggregator,  # 可选，默认拼接所有答案
)

# 执行编排（所有 Agent 接收相同的输入）
result = await orch.run("请从不同角度分析人工智能的影响")

print("聚合结果:", result.final_answer)
```

**特点：**
- 所有 Agent 并行执行，接收相同的输入
- 结果通过聚合函数合并
- 单个 Agent 失败不影响其他 Agent

### 3.3 辩论编排

```python
from app.orchestration import DebateOrchestrator, create_role_agent

# 创建辩论双方
pro = create_role_agent("researcher", agent=local_agent)
con = create_role_agent("critic", agent=local_agent)
judge = create_role_agent("planner", agent=local_agent)

# 创建辩论编排器
orch = DebateOrchestrator(
    pro_agent=pro,
    con_agent=con,
    judge_agent=judge,  # 可选，None=自动裁决
    rounds=2,            # 辩论轮数
)

# 执行辩论
result = await orch.run("人工智能是否会取代人类工作？")

print("辩论结果:", result.final_answer)
print("正方发言:", result.agent_results.get("pro_round_0"))
print("反方发言:", result.agent_results.get("con_round_0"))
```

**特点：**
- 正方和反方交替发言
- 支持多轮辩论
- 可使用裁判 Agent 或自动裁决（基于论据长度）

### 3.4 投票编排

```python
from app.orchestration import VoteOrchestrator

# 创建投票编排器
orch = VoteOrchestrator(
    agents=[researcher, coder, critic, writer, planner],
    options=["方案A", "方案B", "方案C"],  # 可选，None=自由回答
    majority_threshold=0.5,  # 多数决阈值
)

# 执行投票
result = await orch.run("我们应该选择哪个技术方案？")

print("投票结果:", result.final_answer)
print("各 Agent 投票:", result.metadata["votes"])
```

**特点：**
- 多个 Agent 并行投票
- 支持选项投票或自由回答
- 多数决规则，可配置阈值

### 3.5 层级编排

```python
from app.orchestration import HierarchicalOrchestrator

# 创建层级编排器
manager = create_role_agent("planner", agent=local_agent)
workers = [
    create_role_agent("researcher", agent=local_agent),
    create_role_agent("coder", agent=local_agent),
    create_role_agent("writer", agent=local_agent),
]

orch = HierarchicalOrchestrator(
    manager=manager,
    workers=workers,
    max_subtasks=5,  # 最大子任务数
)

# 执行层级编排
result = await orch.run("开发一个智能客服系统")

print("最终答案:", result.final_answer)
print("子任务:", result.metadata["subtasks"])
```

**特点：**
- Manager 负责任务分解和结果汇总
- Workers 并行执行子任务（轮询分配）
- 适合复杂任务的分而治之

## 4. 编排器工厂

```python
from app.orchestration import create_orchestrator

# 使用工厂函数创建编排器
orch = create_orchestrator(
    mode="parallel",  # sequential/parallel/debate/vote/hierarchical
    agents=[researcher, coder, writer],
)

result = await orch.run("任务描述")
```

## 5. 编排结果

所有编排模式返回统一的 `OrchestrationResult`：

```python
@dataclass
class OrchestrationResult:
    mode: str                    # 编排模式
    final_answer: str            # 最终答案
    agent_results: Dict[str, Dict]  # 各 Agent 的结果
    errors: List[str]            # 错误列表
    metadata: Dict[str, Any]     # 元数据
```

## 6. A2A 协议集成

AxiomSynapse 的多智能体编排与 A2A (Agent-to-Agent) 协议兼容：

```python
from app.a2a_registry import A2ARegistry
from app.orchestration import RoleAgent, ParallelOrchestrator

# 注册远程 Agent
registry = A2ARegistry()
registry.register("agent1", "http://agent1:8000/a2a", name="Agent 1")
registry.register("agent2", "http://agent2:8000/a2a", name="Agent 2")

# 发现并创建远程 Agent
agents = []
for entry in registry.list():
    role = AgentRole(name=entry["name"])
    agent = RoleAgent(role, a2a_url=entry["card_url"])
    agents.append(agent)

# 跨进程编排
orch = ParallelOrchestrator(agents)
result = await orch.run("分布式任务")
```

## 7. 最佳实践

### 7.1 选择编排模式
- **流水线任务** → 顺序编排
- **多角度分析** → 并行编排
- **争议性问题** → 辩论编排
- **决策问题** → 投票编排
- **复杂任务** → 层级编排

### 7.2 角色设计
- 每个角色有明确的职责和系统提示词
- 限制角色的工具集，避免越权
- 根据任务特点调整温度参数（创造性任务高温度，分析任务低温度）

### 7.3 错误处理
- 编排器会自动收集各 Agent 的错误
- 顺序编排遇错停止，并行编排单个失败不影响其他
- 可通过 `result.errors` 查看所有错误

## 8. 相关文档

- [架构详解](../architecture.md) - 了解多智能体编排在整体架构中的位置
- [自定义工具](./custom-tools.md) - 为角色配置自定义工具
- [RAG 集成](./rag-integration.md) - 为角色添加检索能力
- [API 参考](../api/README.md) - 完整的编排 API 文档
