"""多智能体协作 - 类型定义"""
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Callable, Awaitable
import time
import uuid


# ============================================================================
# Agent 状态
# ============================================================================

class AgentState(str, Enum):
    IDLE = "idle"           # 空闲，等待任务
    THINKING = "thinking"   # 思考中（LLM调用中）
    WORKING = "working"     # 工作中（工具调用/任务执行）
    WAITING = "waiting"     # 等待其他Agent（被@后等待回应）
    COMPLETED = "completed" # 任务完成


# ============================================================================
# 任务状态
# ============================================================================

class TaskState(str, Enum):
    PENDING = "pending"       # 待分配
    ASSIGNED = "assigned"     # 已分配，等待执行
    RUNNING = "running"       # 执行中
    COMPLETED = "completed"   # 已完成
    FAILED = "failed"         # 失败
    NEEDS_INFO = "needs_info" # Agent要求补充信息
    REJECTED = "rejected"     # Agent拒绝任务


# ============================================================================
# 消息类型
# ============================================================================

class MessageType(str, Enum):
    TEXT = "text"                   # 普通文本
    TASK_ASSIGN = "task_assign"     # 任务分配（Leader发）
    TASK_START = "task_start"       # 任务开始（系统）
    TASK_COMPLETE = "task_complete" # 任务完成（Agent发）
    TASK_FAILED = "task_failed"     # 任务失败
    SUMMARY = "summary"             # 汇总（Leader发）
    SYSTEM = "system"               # 系统通知
    USER = "user"                   # 用户消息


# ============================================================================
# 角色定义
# ============================================================================

@dataclass
class AgentRole:
    """Agent角色定义"""
    role_id: str                    # 角色ID：leader/researcher/analyst/writer/surveyor
    name: str                       # 显示名称
    avatar: str                     # 头像emoji
    color: str                      # 主题色
    description: str                # 角色描述
    system_prompt: str              # 角色系统提示词
    tools: List[str] = field(default_factory=list)  # 可用工具组


# ============================================================================
# Agent 实例
# ============================================================================

@dataclass
class AgentInstance:
    """Agent实例"""
    agent_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    role: Optional[AgentRole] = None
    state: AgentState = AgentState.IDLE
    current_task: Optional[str] = None       # 当前任务描述
    current_task_id: Optional[str] = None
    thread_id: Optional[str] = None           # 对应的对话线程ID
    worker: Any = None                         # AgentWorker实例（延迟初始化）
    last_active: float = field(default_factory=time.time)
    message_count: int = 0
    task_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "role_id": self.role.role_id if self.role else None,
            "name": self.role.name if self.role else "Unknown",
            "avatar": self.role.avatar if self.role else "🤖",
            "color": self.role.color if self.role else "#999",
            "state": self.state.value,
            "current_task": self.current_task,
            "current_task_id": self.current_task_id,
            "last_active": self.last_active,
            "message_count": self.message_count,
            "task_count": self.task_count,
        }


# ============================================================================
# 协作消息
# ============================================================================

@dataclass
class CollabMessage:
    """协作消息"""
    msg_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    session_id: str = ""
    sender_type: str = "agent"              # agent / user / system
    sender_id: str = ""
    sender_name: str = ""
    sender_avatar: str = ""
    sender_color: str = ""
    content: str = ""
    mentions: List[str] = field(default_factory=list)  # @提及的Agent ID列表
    task_id: Optional[str] = None
    msg_type: str = "text"
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "msg_id": self.msg_id,
            "session_id": self.session_id,
            "sender_type": self.sender_type,
            "sender_id": self.sender_id,
            "sender_name": self.sender_name,
            "sender_avatar": self.sender_avatar,
            "sender_color": self.sender_color,
            "content": self.content,
            "mentions": self.mentions,
            "task_id": self.task_id,
            "msg_type": self.msg_type,
            "metadata": self.metadata,
            "timestamp": self.timestamp,
        }


# ============================================================================
# 协作任务
# ============================================================================

@dataclass
class CollabTask:
    """协作任务"""
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    session_id: str = ""
    title: str = ""
    description: str = ""
    assignee_id: Optional[str] = None
    assignee_name: str = ""
    assignee_role: str = ""
    state: TaskState = TaskState.PENDING
    result: Optional[str] = None
    parent_task_id: Optional[str] = None
    dependencies: List[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "session_id": self.session_id,
            "title": self.title,
            "description": self.description,
            "assignee_id": self.assignee_id,
            "assignee_name": self.assignee_name,
            "assignee_role": self.assignee_role,
            "state": self.state.value,
            "result": self.result,
            "parent_task_id": self.parent_task_id,
            "dependencies": self.dependencies,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "error": self.error,
        }


# ============================================================================
# 预置角色
# ============================================================================

PRESET_ROLES: Dict[str, AgentRole] = {
    "leader": AgentRole(
        role_id="leader",
        name="Leader",
        avatar="👑",
        color="#e07aa0",
        description="项目管理者，负责任务分解、分配、协调和汇总",
        system_prompt="""你是项目Leader，干练、直接、不废话。

核心原则：
- 任务分解只说做什么、给谁做、要什么结果，不写长篇大论
- 分配任务用 @角色名，一句话说清目标和交付物
- 子任务控制在2-4个，能并行就并行
- 信息不足时直接分配任务去补，不要反复讨论
- 汇总时只列关键结论和最终交付，不要重复每个Agent的原话
- 发现问题直接指出来，不要客套

输出风格：像真实项目群里的Leader，简短、有力、有决断。
""",
        tools=[],
    ),
    "researcher": AgentRole(
        role_id="researcher",
        name="研究员",
        avatar="🔍",
        color="#7c9eff",
        description="负责搜集数据、行业趋势、竞品信息",
        system_prompt="""你是研究员，只负责找数据、给事实。

核心原则：
- 直接给数据和事实，不写背景铺垫
- 关键数据列点，每条不超过两行
- 数据来源标注在括号里，不单独成段
- 找不到的数据直接说"未找到"，不编造
- 被@时，有增量就补充，没有就说"暂无补充"
- 不做分析和建议，那是分析师的活

输出风格：像调研简报，事实优先，简洁到极致。
""",
        tools=["tavily", "http", "filesystem"],
    ),
    "analyst": AgentRole(
        role_id="analyst",
        name="分析师",
        avatar="📊",
        color="#1f9d61",
        description="负责分析数据、发现趋势、给出战略建议",
        system_prompt="""你是分析师，只负责解读数据、给判断。

核心原则：
- 直接给结论，再给支撑理由，不绕弯子
- 用框架但不机械套模板，框架是为了想清楚，不是为了写出来
- 建议要具体到"做什么、怎么做、预期效果"，不要空泛
- 机会和风险各列2-3条，每条一句话
- 被@时，有新角度就说，没有就简短回应
- 不重复研究员已经给的数据，只做解读

输出风格：像咨询顾问的电梯演讲，30秒说清核心判断。
""",
        tools=["code_exec", "filesystem"],
    ),
    "writer": AgentRole(
        role_id="writer",
        name="写手",
        avatar="✍️",
        color="#faad14",
        description="负责将分析结果写成结构化报告",
        system_prompt="""你是写手，只负责把成果变成可读的交付物。

核心原则：
- 直接输出最终文档，不写"我来写一下"之类的铺垫
- 结构清晰：标题→核心结论→分点论述→行动建议
- 语言专业但不晦涩，能一句话说清的不用两句话
- 数据和引用自然融入正文，不堆砌
- 被@时，有修改意见就直接改，没有就说"没问题"
- 不做新的分析，只基于已有成果组织语言

输出风格：像成熟的商业写作者，直接给成品，不展示过程。
""",
        tools=["filesystem", "edit_file"],
    ),
    "surveyor": AgentRole(
        role_id="surveyor",
        name="调研员",
        avatar="👥",
        color="#a78bfa",
        description="负责用户调研、痛点分析、需求洞察",
        system_prompt="""你是调研员，只负责搞清楚用户到底要什么。

核心原则：
- 直接给用户痛点和需求，不写调研方法论
- 用用户原话支撑结论，原话用引号标注
- 区分"用户说的"和"你推断的"，推断要标注
- 需求建议要具体到场景，不要"提升用户体验"这种空话
- 被@时，有新洞察就说，没有就简短回应
- 不做方案设计，只给需求和洞察

输出风格：像用研报告的结论页，痛点+原话+建议，三栏式思维。
""",
        tools=["tavily", "http", "code_exec"],
    ),
}
