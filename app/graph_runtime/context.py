"""graph_runtime/context.py — 节点执行上下文。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Set
import contextvars

_ACTIVE_STATE: "contextvars.ContextVar[Any]" = contextvars.ContextVar("active_state", default=None)

def active_state() -> Any:
    """返回当前工具调用所属的 state（无运行上下文时为 None）。"""
    return _ACTIVE_STATE.get()

@dataclass
class NodeContext:
    """节点执行上下文：包含节点函数所需的所有核心依赖。"""

    router: Any  # LLMRouter：LLM 调用
    registry: Any  # ToolRegistry：工具注册表
    saver: Any  # BaseCheckpointSaver：检查点保存器
    memory: Any  # BaseMemoryStore：记忆存储
    config: Dict[str, Any] = field(default_factory=dict)  # 配置字典

    active_groups: Optional[Set[str]] = None  # 激活工具组
    _thread_active_groups: Dict[str, Set[str]] = field(default_factory=dict)  # 按线程隔离的按需激活工具组
    sensitive: Set[str] = field(default_factory=set)  # 敏感工具名单
    hitl_mode: str = "default"  # HITL 审批模式
    _tool_cache: Dict[str, Any] = field(default_factory=dict)  # 工具缓存
    _tool_cache_ttl: int = 300  # 工具缓存 TTL（秒）
    _tool_stop_locks: Dict[str, str] = field(default_factory=dict)  # 工具停止锁
    _group_failures: Dict[str, Dict[str, int]] = field(default_factory=dict)  # 组失败计数（per-thread）
    _global_group_failures: Dict[str, int] = field(default_factory=dict)  # 全局组失败计数

    _active_model: Optional[str] = None  # 当前模型
    _stream_cb_ctx: Any = None  # 流式回调上下文
    _reasoning_cb_ctx: Any = None  # 推理回调上下文
    _cot: bool = False  # 思维链模式

    graph_spec: Optional[Dict[str, Any]] = None  # 图拓扑
    max_steps: int = 0  # 0 表示不限
    max_empty_yields: int = 0  # 0 表示不限
    max_tool_result_chars: int = 0  # 0 表示完整保留工具输出
    enable_planning: bool = True  # 启用规划
    max_replans: int = 2  # 最大重规划次数
    enable_verification: bool = True  # 启用验证
    max_verifications: int = 0  # 0 表示验证失败后继续修正
    router_fail_threshold: int = 3  # 路由器失败阈值
    scene_hint: str = ""  # 场景提示
    _explore_nudge_at: int = 0  # 探索提示位置

    build_tools: Optional[Callable] = None  # 构建工具列表
    _build_tools: Optional[Callable] = None  # 构建工具列表（带下划线别名）
    objective_verify: Optional[Callable] = None  # 客观验证
    _objective_verify: Optional[Callable] = None  # 客观验证（带下划线别名）
    check_anomaly: Optional[Callable] = None  # 异常检测
    _check_anomaly: Optional[Callable] = None  # 异常检测（带下划线别名）
    is_transport_failure: Optional[Callable] = None  # 传输失败检测
    _is_transport_failure: Optional[Callable] = None  # 传输失败检测（带下划线别名）
    catalog_prompt: Optional[Callable] = None  # 工具目录
    _catalog_prompt: Optional[Callable] = None  # 工具目录（带下划线别名）
    skill_directory: Optional[Callable] = None  # 技能目录
    _skill_directory: Optional[Callable] = None  # 技能目录（带下划线别名）
    parallel_subrun: Optional[Callable] = None  # 并行子运行
    _parallel_subrun: Optional[Callable] = None  # 并行子运行（带下划线别名）

    keys: Any = None  # API keys
    graph_runtime: Any = None  # 图运行时（反向引用，用于程序图桥接）
    agent: Any = None  # agent 反向引用（渐进式解耦：回调函数仍需 agent）

    @classmethod
    def from_agent(cls, agent: Any) -> "NodeContext":
        """从 agent 构建 NodeContext，提取所有节点执行所需的依赖。"""
        return cls(
            router=getattr(agent, "router", None),
            registry=getattr(agent, "registry", None),
            saver=getattr(agent, "saver", None),
            memory=getattr(agent, "_memory", None),
            config=getattr(agent, "config", {}),
            active_groups=getattr(agent, "active_groups", None),
            _thread_active_groups=getattr(agent, "_thread_active_groups", {}),
            sensitive=getattr(agent, "sensitive", set()),
            hitl_mode=getattr(agent, "hitl_mode", "default"),
            _tool_cache=getattr(agent, "_tool_cache", {}),
            _tool_cache_ttl=getattr(agent, "_tool_cache_ttl", 300),
            _tool_stop_locks=getattr(agent, "_tool_stop_locks", {}),
            _group_failures=getattr(agent, "_group_failures", {}),
            _global_group_failures=getattr(agent, "_global_group_failures", {}),
            _active_model=getattr(agent, "_active_model", None) if callable(getattr(agent, "_active_model", None)) else getattr(agent, "_active_model", None),
            _stream_cb_ctx=getattr(agent, "_stream_cb_ctx", None),
            _reasoning_cb_ctx=getattr(agent, "_reasoning_cb_ctx", None),
            _cot=getattr(agent, "_cot", False),
            graph_spec=getattr(agent, "graph_spec", None),
            max_steps=getattr(agent, "max_steps", 0),
            max_empty_yields=getattr(agent, "max_empty_yields", 0),
            max_tool_result_chars=getattr(agent, "max_tool_result_chars", 0),
            enable_planning=getattr(agent, "enable_planning", True),
            max_replans=getattr(agent, "max_replans", 2),
            enable_verification=getattr(agent, "enable_verification", True),
            max_verifications=getattr(agent, "max_verifications", 0),
            router_fail_threshold=getattr(agent, "router_fail_threshold", 3),
            scene_hint=getattr(agent, "scene_hint", ""),
            _explore_nudge_at=getattr(agent, "_explore_nudge_at", 0),
            build_tools=getattr(agent, "_build_tools", None),
            _build_tools=getattr(agent, "_build_tools", None),
            objective_verify=getattr(agent, "_objective_verify", None),
            _objective_verify=getattr(agent, "_objective_verify", None),
            check_anomaly=getattr(agent, "_check_anomaly", None),
            _check_anomaly=getattr(agent, "_check_anomaly", None),
            is_transport_failure=getattr(agent, "_is_transport_failure", None),
            _is_transport_failure=getattr(agent, "_is_transport_failure", None),
            catalog_prompt=getattr(agent, "_catalog_prompt", None),
            _catalog_prompt=getattr(agent, "_catalog_prompt", None),
            skill_directory=getattr(agent, "_skill_directory", None),
            _skill_directory=getattr(agent, "_skill_directory", None),
            parallel_subrun=getattr(agent, "_parallel_subrun", None),
            _parallel_subrun=getattr(agent, "_parallel_subrun", None),
            keys=getattr(agent, "keys", None),
            graph_runtime=getattr(agent, "graph_runtime", None),
            agent=agent,  # 反向引用（渐进式解耦：回调函数仍需 agent）
        )

    def sync_to_agent(self, agent: Any) -> None:
        """将 NodeContext 的可变状态同步回 agent。"""
        if hasattr(agent, "_tool_cache"):
            agent._tool_cache = self._tool_cache
        if hasattr(agent, "_tool_stop_locks"):
            agent._tool_stop_locks = self._tool_stop_locks
        if hasattr(agent, "_group_failures"):
            agent._group_failures = self._group_failures
        if hasattr(agent, "_global_group_failures"):
            agent._global_group_failures = self._global_group_failures
        if hasattr(agent, "graph_spec"):
            agent.graph_spec = self.graph_spec

    _SYNC_TO_AGENT_ATTRS = {"hitl_mode", "scene_hint", "active_groups"}

    def __setattr__(self, name: str, value: Any) -> None:
        """设置属性时自动同步到 agent（仅对需要同步的属性）。"""
        super().__setattr__(name, value)
        if name in self._SYNC_TO_AGENT_ATTRS and hasattr(self, "agent") and self.agent is not None:
            if hasattr(self.agent, name):
                setattr(self.agent, name, value)
