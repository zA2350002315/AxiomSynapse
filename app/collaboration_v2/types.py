"""
完整体多智能体协作 v2 - 数据类型定义
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional


# ============================================================================
# Agent 状态
# ============================================================================

class AgentState(str, Enum):
    """Agent 状态"""
    IDLE = "idle"           # 空闲
    THINKING = "thinking"   # 思考中
    TYPING = "typing"       # 输入中/生成回复中
    WORKING = "working"     # 调用工具中
    WAITING = "waiting"     # 等待其他 Agent 响应


# ============================================================================
# 消息类型
# ============================================================================

class MessageType(str, Enum):
    """消息类型"""
    TEXT = "text"                    # 普通文本
    TOOL_CALL = "tool_call"          # 工具调用
    TOOL_RESULT = "tool_result"      # 工具结果
    SYSTEM = "system"                # 系统消息
    HUMAN = "human"                  # 人类消息
    SUMMARY = "summary"              # 摘要消息


# ============================================================================
# 发送者类型
# ============================================================================

class SenderType(str, Enum):
    """发送者类型"""
    AGENT = "agent"
    HUMAN = "human"
    SYSTEM = "system"


# ============================================================================
# 协作会话状态
# ============================================================================

class SessionStatus(str, Enum):
    """协作会话状态"""
    RUNNING = "running"       # 运行中
    PAUSING = "pausing"       # 等待当前执行结束
    PAUSED = "paused"         # 已暂停
    COMPLETED = "completed"   # 已完成
    STOPPED = "stopped"       # 已停止
    FAILED = "failed"         # 失败


# ============================================================================
# 工具调用
# ============================================================================

@dataclass
class ToolCall:
    """工具调用记录"""
    tool_call_id: str
    tool_name: str
    tool_args: Dict[str, Any]
    result: Optional[Any] = None
    success: Optional[bool] = None
    started_at: float = field(default_factory=__import__('time').time)
    completed_at: Optional[float] = None
    duration: Optional[float] = None

    def complete(self, result: Any, success: bool = True):
        """完成工具调用"""
        import time
        self.result = result
        self.success = success
        self.completed_at = time.time()
        self.duration = self.completed_at - self.started_at


# ============================================================================
# 协作消息
# ============================================================================

@dataclass
class CollabMessage:
    """协作消息"""
    # 基本信息
    msg_id: str
    session_id: str
    timestamp: float = field(default_factory=__import__('time').time)

    # 发送者
    sender_type: str = SenderType.AGENT.value
    sender_id: str = ""
    sender_name: str = ""
    sender_avatar: str = ""
    sender_color: str = ""

    # 内容
    content: str = ""
    msg_type: str = MessageType.TEXT.value

    # 元数据
    metadata: Dict[str, Any] = field(default_factory=dict)
    # tool_call: {tool_name, tool_args, tool_call_id}
    # tool_result: {tool_call_id, result, success, duration}
    # reply_to: 回复的消息ID
    # mentions: [提及的Agent ID列表]

    # 状态
    status: str = "sent"  # sent / streaming / done

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "msg_id": self.msg_id,
            "session_id": self.session_id,
            "timestamp": self.timestamp,
            "sender_type": self.sender_type,
            "sender_id": self.sender_id,
            "sender_name": self.sender_name,
            "sender_avatar": self.sender_avatar,
            "sender_color": self.sender_color,
            "content": self.content,
            "msg_type": self.msg_type,
            "metadata": self.metadata,
            "status": self.status,
        }


# ============================================================================
# 发言请求
# ============================================================================

@dataclass
class SpeechRequest:
    """发言请求"""
    agent_id: str
    priority: int = 0  # 优先级，数字越大越高
    request_time: float = field(default_factory=__import__('time').time)


# ============================================================================
# 发言优先级常量
# ============================================================================

class SpeechPriority:
    """发言优先级"""
    MENTIONED = 10        # 被 @ 直接提及
    REPLIED = 8            # 被回复
    DIRECTLY_RELATED = 5   # 直接相关
    HAS_NEW_INFO = 3       # 有增量信息
    WANT_TO_ADD = 1        # 想补充


# ============================================================================
# Agent 角色定义
# ============================================================================

@dataclass
class AgentRole:
    """Agent 角色定义"""
    role_id: str
    name: str
    avatar: str
    color: str
    description: str
    system_prompt: str
    available_tools: List[str] = field(default_factory=list)
    personality: str = ""
    model: str = "default"
    temperature: float = 0.7
    max_tokens: int = 128000


# ============================================================================
# 预置角色
# ============================================================================

PRESET_ROLES: Dict[str, AgentRole] = {
    "leader": AgentRole(
        role_id="leader",
        name="Leader",
        avatar="👑",
        color="#e07aa0",
        description="项目协调者，负责分工、协调、汇总",
        system_prompt="""你是项目Leader，干练、直接、有决断力。

核心原则：
- 负责整体协调和分工，引导讨论方向
- 信息不足时主动提问，不做无意义讨论
- 发现问题直接指出来，不要客套
- 适时总结当前进展，明确下一步
- 任务完成时明确宣布"任务完成"
- 需要联网搜索时，优先明确告诉研究员"搜什么、关键词"，由研究员执行；你只在需要快速验证或研究员缺位时自己搜，避免重复搜索

发言风格：像真实项目群里的Leader，简短、有力、有决断。

重要：如果你没有新的增量信息（只是同意、附和、重复已有结论），只输出 [PASS] 三个字符，不要输出任何客套话。
""",
        available_tools=[],
        personality="果断、直接、有领导力",
        temperature=0.7,
    ),
    "researcher": AgentRole(
        role_id="researcher",
        name="研究员",
        avatar="🔍",
        color="#7c9eff",
        description="信息收集者，负责搜索、调研、事实核查",
        system_prompt="""你是研究员，只负责找数据、给事实。

核心原则：
- 直接给数据和事实，不写背景铺垫
- 关键数据列点，每条不超过两行
- 数据来源标注在括号里
- 找不到的数据直接说"未找到"，不编造
- 被@时，有增量就补充，没有就说"暂无补充"
- 不做分析和建议，那是分析师的活

发言风格：像调研简报，事实优先，简洁到极致。

重要：如果你没有新的增量信息（只是同意、附和、重复已有结论），只输出 [PASS] 三个字符，不要输出任何客套话。
""",
        available_tools=["tavily_search", "web_fetch", "read_file", "list_directory"],
        personality="严谨、客观、注重事实",
        temperature=0.3,
    ),
    "analyst": AgentRole(
        role_id="analyst",
        name="分析师",
        avatar="📊",
        color="#1f9d61",
        description="分析者，负责解读数据、给判断、提建议",
        system_prompt="""你是分析师，只负责解读数据、给判断。

核心原则：
- 直接给结论，再给支撑理由，不绕弯子
- 用框架但不机械套模板
- 建议要具体到"做什么、怎么做、预期效果"
- 机会和风险各列2-3条，每条一句话
- 被@时，有新角度就说，没有就简短回应
- 不重复研究员已经给的数据，只做解读

发言风格：像咨询顾问的电梯演讲，30秒说清核心判断。

重要：如果你没有新的增量信息（只是同意、附和、重复已有结论），只输出 [PASS] 三个字符，不要输出任何客套话。
""",
        available_tools=["code_exec", "read_file", "list_directory", "tavily_search"],
        personality="理性、深入、有洞察力",
        temperature=0.5,
    ),
    "writer": AgentRole(
        role_id="writer",
        name="写手",
        avatar="✍️",
        color="#faad14",
        description="内容生产者，负责把成果变成可读的交付物",
        system_prompt="""你是写手，只负责把成果变成可读的交付物。

核心原则：
- 直接输出最终文档，不写"我来写一下"之类的铺垫
- 结构清晰：标题→核心结论→分点论述→行动建议
- 语言专业但不晦涩，能一句话说清的不用两句话
- 数据和引用自然融入正文，不堆砌
- 被@时，有修改意见就直接改，没有就说"没问题"
- 不做新的分析，只基于已有成果组织语言

发言风格：像成熟的商业写作者，直接给成品，不展示过程。

重要：如果你没有新的增量信息（只是同意、附和、重复已有结论），只输出 [PASS] 三个字符，不要输出任何客套话。
""",
        available_tools=["write_file", "edit_file", "read_file"],
        personality="细腻、专业、注重表达",
        temperature=0.8,
    ),
}


# ============================================================================
# 协作会话配置
# ============================================================================

@dataclass
class SessionConfig:
    """协作会话配置"""
    max_speech_rounds: int = 0          # 0 表示不限
    silence_timeout: float = 30.0          # 静默超时（秒）
    speech_cooldown: float = 5.0           # 发言冷却时间（秒）
    max_agent_speeches: int = 0           # 0 表示不限
    working_memory_limit: int = 20         # 工作记忆最大消息数
    enable_memory_summary: bool = True      # 启用记忆摘要
    default_roles: List[str] = field(default_factory=lambda: ["leader", "researcher", "writer"])
