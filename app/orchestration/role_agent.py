"""app/orchestration/role_agent.py — 角色智能体定义。

RoleAgent：角色定义（system prompt + 工具集 + 模型），是多智能体编排的基本单元。
与现有 ToolAgent 兼容，可以包装为 A2A 协议的远程 agent。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set


@dataclass
class AgentRole:
    """智能体角色定义。

    包含角色的基本属性：名称、描述、系统提示词、工具集、模型配置。
    可以用于创建 RoleAgent 实例，或作为编排中的角色模板。
    """
    name: str  # 角色名称（唯一标识）
    description: str = ""  # 角色描述
    system_prompt: str = ""  # 系统提示词
    tools: List[str] = field(default_factory=list)  # 允许使用的工具列表（空=全部）
    model: Optional[str] = None  # 使用的模型（None=默认）
    temperature: float = 0.7  # 温度参数
    max_tokens: Optional[int] = None  # 最大 token 数
    tool_groups: Optional[Set[str]] = None  # 允许的工具组（None=全部）
    sensitive_tools: Optional[Set[str]] = None  # 敏感工具名单（None=默认）
    hitl_mode: str = "default"  # HITL 审批模式

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（用于序列化/传输）。"""
        return {
            "name": self.name,
            "description": self.description,
            "system_prompt": self.system_prompt,
            "tools": self.tools,
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "tool_groups": list(self.tool_groups) if self.tool_groups else None,
            "sensitive_tools": list(self.sensitive_tools) if self.sensitive_tools else None,
            "hitl_mode": self.hitl_mode,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AgentRole":
        """从字典创建角色定义。"""
        return cls(
            name=data["name"],
            description=data.get("description", ""),
            system_prompt=data.get("system_prompt", ""),
            tools=data.get("tools", []),
            model=data.get("model"),
            temperature=data.get("temperature", 0.7),
            max_tokens=data.get("max_tokens"),
            tool_groups=set(data["tool_groups"]) if data.get("tool_groups") else None,
            sensitive_tools=set(data["sensitive_tools"]) if data.get("sensitive_tools") else None,
            hitl_mode=data.get("hitl_mode", "default"),
        )


class RoleAgent:
    """角色智能体：基于 AgentRole 的智能体包装器。

    可以包装现有的 ToolAgent 实例，或作为远程 A2A agent 的本地代理。
    支持角色切换、工具过滤、模型配置等。
    """

    def __init__(
        self,
        role: AgentRole,
        agent: Any = None,
        *,
        a2a_url: Optional[str] = None,
        a2a_client: Any = None,
    ):
        """初始化角色智能体。

        Args:
            role: 角色定义
            agent: 本地 ToolAgent 实例（与 a2a_url 二选一）
            a2a_url: 远程 A2A agent 的 URL（与 agent 二选一）
            a2a_client: A2A 客户端实例（可选，默认自动创建）
        """
        self.role = role
        self._agent = agent
        self._a2a_url = a2a_url
        self._a2a_client = a2a_client
        self._is_remote = a2a_url is not None

    @property
    def name(self) -> str:
        """角色名称。"""
        return self.role.name

    @property
    def is_remote(self) -> bool:
        """是否为远程 agent。"""
        return self._is_remote

    async def run(
        self,
        message: str,
        *,
        thread_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """运行智能体。

        Args:
            message: 用户消息
            thread_id: 会话 ID（可选）
            context: 上下文数据（可选）

        Returns:
            执行结果字典（reply / tools_used / error 等）
        """
        if self._is_remote:
            return await self._run_remote(message, thread_id=thread_id, context=context)
        return await self._run_local(message, thread_id=thread_id, context=context)

    async def _run_local(
        self,
        message: str,
        *,
        thread_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """运行本地 agent。"""
        if self._agent is None:
            return {"error": "local agent not configured", "reply": None}

        if hasattr(self._agent, "registry") and not getattr(self._agent, "_role_configured", False):
            self._agent = clone_agent_for_role(self.role, self._agent)
        return await self._agent.run(
            thread_id or self.role.name, message, model=self.role.model)

    async def _run_remote(
        self,
        message: str,
        *,
        thread_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """运行远程 A2A agent。"""
        if self._a2a_client is None:
            from app.a2a_client import A2AClient
            self._a2a_client = A2AClient(self._a2a_url)

        try:
            result = await self._a2a_client.send_task(
                message,
                thread_id=thread_id,
                context=context,
            )
            return result
        except Exception as exc:
            return {"error": str(exc), "reply": None}

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（用于序列化/传输）。"""
        return {
            "role": self.role.to_dict(),
            "is_remote": self._is_remote,
            "a2a_url": self._a2a_url,
        }


# ============================================================================
# 预定义角色
# ============================================================================

# 常见角色模板，可直接使用或作为参考
PREDEFINED_ROLES = {
    "researcher": AgentRole(
        name="researcher",
        description="研究专家：擅长信息检索、分析和总结",
        system_prompt="你是一个研究专家，擅长信息检索、分析和总结。请使用工具获取准确信息，并给出结构化的分析报告。",
        tools=["web_fetch", "web_search", "http_get", "http_post"],
        temperature=0.3,
    ),
    "coder": AgentRole(
        name="coder",
        description="编程专家：擅长代码编写、调试和重构",
        system_prompt="你是一个编程专家，擅长代码编写、调试和重构。请编写清晰、可维护的代码，并给出详细的解释。",
        tools=["write_file", "read_file", "powershell", "code_exec"],
        temperature=0.2,
    ),
    "critic": AgentRole(
        name="critic",
        description="批评家：擅长发现问题、提出改进建议",
        system_prompt="你是一个批评家，擅长发现问题、提出改进建议。请客观、深入地分析内容，指出优点和不足，并给出具体的改进建议。",
        tools=[],
        temperature=0.5,
    ),
    "writer": AgentRole(
        name="writer",
        description="写作专家：擅长文案创作、内容编辑",
        system_prompt="你是一个写作专家，擅长文案创作、内容编辑。请根据需求创作高质量的内容，注意语言流畅、结构清晰。",
        tools=[],
        temperature=0.8,
    ),
    "planner": AgentRole(
        name="planner",
        description="规划专家：擅长任务分解、进度规划",
        system_prompt="你是一个规划专家，擅长任务分解、进度规划。请将复杂任务分解为可执行的步骤，并给出合理的时间安排。",
        tools=[],
        temperature=0.4,
    ),
}


def create_role_agent(
    role_name: str,
    *,
    agent: Any = None,
    a2a_url: Optional[str] = None,
    clone_agent: bool = False,
    **role_overrides,
) -> RoleAgent:
    """创建角色智能体（便捷函数）。

    Args:
        role_name: 角色名称（可以是预定义角色或自定义角色）
        agent: 本地 ToolAgent 实例
        a2a_url: 远程 A2A agent URL
        clone_agent: 是否为该角色创建独立的 agent 实例（共享核心资源，隔离状态）。
            True 时基于 agent 克隆独立实例，避免多角色状态冲突；
            False 时共享 agent 实例（可能有 active_groups/hitl_mode 等状态冲突）。
        **role_overrides: 覆盖角色定义的字段

    Returns:
        RoleAgent 实例
    """
    # 查找预定义角色
    role = PREDEFINED_ROLES.get(role_name)
    if role is None:
        # 创建自定义角色
        role = AgentRole(name=role_name, **role_overrides)
    elif role_overrides:
        # 覆盖预定义角色的字段
        role_dict = role.to_dict()
        role_dict.update(role_overrides)
        role = AgentRole.from_dict(role_dict)

    # 如需克隆，为角色创建独立的 agent 实例
    role_agent = agent
    if clone_agent and agent is not None:
        role_agent = clone_agent_for_role(role, agent)

    return RoleAgent(role, agent=role_agent, a2a_url=a2a_url)


def clone_agent_for_role(role: AgentRole, base_agent: Any) -> Any:
    """基于主 agent 创建独立的角色 agent 实例（共享核心资源，隔离状态）。

    共享资源：
    - registry：工具注册表（只读，已包含所有内置工具和 MCP 工具）
    - saver：检查点保存器（每个角色有独立 thread_id，不会冲突）
    - memory：记忆存储（共享记忆库）
    - router：LLM 路由器（共享 LLM 连接池）

    隔离状态：
    - active_groups：角色特定的工具组
    - sensitive：角色特定的敏感工具名单
    - hitl_mode：角色特定的审批模式
    - _tool_cache：工具缓存（独立避免冲突）
    - _programs：程序缓存（独立避免冲突）

    Args:
        role: 角色定义
        base_agent: 主 agent 实例（ToolAgent）

    Returns:
        独立的 ToolAgent 实例，已应用角色配置
    """
    from app.agent_engine import ToolAgent

    # 创建新的 agent 实例，传入主 agent 的配置
    new_agent = ToolAgent(
        env=getattr(base_agent, '_env', None),
        model=getattr(base_agent, 'model', None),
        base_url=getattr(base_agent, 'base_url', 'https://api.deepseek.com/v1'),
        api_key=getattr(base_agent, 'api_key', None),
        sensitive_tools=set(base_agent.sensitive) if base_agent.sensitive else None,
        hitl_mode=base_agent.hitl_mode,
        active_groups=list(base_agent.active_groups) if base_agent.active_groups else None,
        max_tool_result_chars=getattr(base_agent, 'max_tool_result_chars', 16000),
        max_context_tokens=getattr(base_agent, 'max_context_tokens', 24000),
        max_steps=getattr(base_agent, 'max_steps', 0),
        enable_planning=getattr(base_agent, 'enable_planning', True),
        enable_verification=getattr(base_agent, 'enable_verification', True),
        memory=getattr(base_agent, '_memory', None),  # 共享记忆存储
    )

    # 共享核心资源（替换构造函数中创建的独立实例）
    import copy
    new_agent.registry = copy.copy(base_agent.registry)
    new_agent.registry._tools = dict(base_agent.registry._tools)
    new_agent.registry._param_models = dict(base_agent.registry._param_models)
    new_agent.registry._schema_cache = dict(base_agent.registry._schema_cache)
    if role.tools:
        for spec in list(new_agent.registry.list_tools()):
            if spec.name not in role.tools:
                new_agent.registry.unregister(spec.name)
    new_agent.saver = base_agent.saver  # 共享检查点保存器
    new_agent.router = base_agent.router  # 共享 LLM 路由器

    # 应用角色配置（覆盖默认值）
    if role.tool_groups:
        new_agent.active_groups = set(role.tool_groups)
    if role.sensitive_tools:
        new_agent.sensitive = set(role.sensitive_tools)
    new_agent.hitl_mode = role.hitl_mode

    new_agent.role_system_prompt = role.system_prompt
    new_agent._role_configured = True
    new_agent._build_graph()
    return new_agent
