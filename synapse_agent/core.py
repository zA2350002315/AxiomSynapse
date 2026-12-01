"""AxiomSynapse · 内核引擎层：状态模型、节点注册、条件路由、异步主循环、步数熔断、Hooks、节点重试（零业务逻辑）。
"""
from __future__ import annotations
from contextvars import ContextVar

checkpoint_observer = ContextVar("checkpoint_observer", default=None)


import asyncio
import inspect
import logging
import time
from uuid import uuid4
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from functools import wraps
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
    Sequence,
    Type,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from pydantic import BaseModel, Field, ValidationError, create_model, model_validator

from .keys import HUMAN_DECISION_KEY, INTERRUPT_KEY

logger = logging.getLogger("synapse_agent")

END = "__END__"


# ============================================================================
# 第 1 层：内核引擎层（零业务逻辑）
# ============================================================================


class SynapseError(Exception):
    """AxiomSynapse 基础异常。"""


class MaxStepsExceededError(SynapseError):
    """step_count 达到 max_steps，防死循环保护触发。"""

    def __init__(self, *, step_count: int, max_steps: int, reason: str = "max_steps") -> None:
        super().__init__(f"Max steps exceeded: reached {step_count} steps (limit {max_steps}, {reason})")
        self.step_count = step_count
        self.max_steps = max_steps
        self.reason = reason


class NodeNotFoundError(SynapseError):
    """引用了未注册的节点（入口、边、路由目标）。"""


class InvalidNodeResultError(SynapseError):
    """节点返回了非 ``SynapseState`` 的值（节点契约违约）。

    节点函数约定返回 SynapseState；返回 dict / 字符串等会让主循环在
    ``state.step_count += 1`` 处崩掉，崩点离真正出错的节点很远。故在此就地校验并
    抛出，直接指名违约节点。属**编程错误**，不参与重试、不降级为 ``state.error``。
    """


class EdgeConflictError(SynapseError):
    """同一源节点重复注册静态边。"""


class LLMError(SynapseError):
    """LLM 适配层错误（网络、HTTP 状态码、响应格式异常）。"""


class NonRetryableError(SynapseError):
    """明确不可重试的错误（如 4xx 鉴权/参数错误、已知无效请求）。

    ``SynapseGraph._execute_node`` 对 ``NonRetryableError`` 实例直接走错误路径、
    不重试——避免把必败的永久性错误反复重试、徒增延迟。重试客户端（如 LLM 适配层）
    对 4xx 这类错误应抛出本类或其子类。
    """


class InterruptSignal(SynapseError):
    """HITL 挂起信号：节点/路由内抛出，图主循环捕获后保存状态并挂起，
    等待人类审批（Approve / 修正意见）后经 ``SynapseGraph.resume`` 继续流转。

    不会触发节点重试（在 ``_execute_node`` 中直接放行穿透）。
    """

    def __init__(self, *, task: str, payload: Dict[str, Any], thread_id: str) -> None:
        super().__init__(f"Interrupt requested: {task}")
        self.task = task
        self.payload = payload
        self.thread_id = thread_id


class SynapseState(BaseModel):
    """在图中流转的全局状态。

    - ``messages``：对话历史（role ∈ system/user/assistant/tool）。
    - ``scratchpad``：瞬态中间变量（节点内/单轮使用的标志、计数器等）。
    - 核心业务状态已提升为显式字段（plan/done/tool_calls 等），类型安全可序列化。
    - 节点通过返回 state（原地修改或新实例）与路由/钩子通信。
    """

    # 基础元数据
    thread_id: str = Field(description="会话/任务唯一ID")
    step_count: int = Field(default=0, description="当前图执行的总步数")
    max_steps: int = Field(default=20, description="最大步数，0 表示不限")
    deadline_ts: Optional[float] = Field(
        default=None, description="本轮墙钟截止时间戳（epoch 秒）；到点在节点间优雅收尾，不中途取消工具")

    # 消息与上下文
    messages: List[Dict[str, Any]] = Field(default_factory=list, description="对话历史消息列表")
    scratchpad: Dict[str, Any] = Field(
        default_factory=dict, description="瞬态临时数据缓冲区（单轮标志/计数器/运行期注入，不跨轮持久化）"
    )

    # === 核心业务状态（从 scratchpad 提升，类型安全可序列化）===
    plan: List[Dict[str, Any]] = Field(default_factory=list, description="任务计划步骤列表")
    plan_origin: Optional[str] = Field(default=None, description="计划来源（planner/manual/subgraph）")
    plan_incomplete: Optional[List[str]] = Field(default=None, description="未完成的计划项")
    done: bool = Field(default=False, description="任务完成标志")
    tool_calls: Optional[List[Dict[str, Any]]] = Field(default=None, description="当前待执行的工具调用")
    tool_calls_log: List[Dict[str, Any]] = Field(default_factory=list, description="工具调用历史日志")
    tools_used: List[str] = Field(default_factory=list, description="已使用的工具名称列表")
    thinking_logs: List[str] = Field(default_factory=list, description="推理思考链日志")
    generated_images: List[str] = Field(default_factory=list, description="生成的图片 URL 列表")
    history_summary: Optional[str] = Field(default=None, description="压缩后的历史摘要")
    parallel_groups: List[List[str]] = Field(default_factory=list, description="并行工具执行组")
    skills_used: List[str] = Field(default_factory=list, description="已使用的技能列表")
    used_memories: List[str] = Field(default_factory=list, description="已检索使用的记忆 ID")
    total_tokens: int = Field(default=0, description="累计总 token 数")
    input_tokens: int = Field(default=0, description="累计输入 token 数")
    cache_read_tokens: int = Field(default=0, description="缓存读取 token 数")
    cache_creation_tokens: int = Field(default=0, description="缓存写入 token 数")

    # 状态控制
    next_node: Optional[str] = Field(default=None, description="动态路由决定的下一节点名称")
    error: Optional[str] = Field(default=None, description="异常信息")
    final_output: Optional[Any] = Field(default=None, description="最终输出结果")

    @model_validator(mode="before")
    @classmethod
    def _coerce_string_fields(cls, data: Any) -> Any:
        """通用字符串类型兜底：遍历所有 str / List[str] / Optional[str] 字段，
        旧数据存的 int/float/bool 自动转 str，避免逐个字段加 validator 枚举不过来。"""
        if not isinstance(data, dict):
            return data
        for field_name, field_info in cls.model_fields.items():
            if field_name not in data:
                continue
            value = data[field_name]
            if value is None:
                continue
            annotation = field_info.annotation
            # List[str]：每个元素转 str
            if hasattr(annotation, "__origin__") and annotation.__origin__ is list:
                args = getattr(annotation, "__args__", ())
                if args and args[0] is str and isinstance(value, list):
                    data[field_name] = [str(x) if x is not None else "" for x in value]
            # str / Optional[str]：标量转 str
            elif annotation is str or (
                hasattr(annotation, "__origin__")
                and annotation.__origin__ is Union
                and type(None) in getattr(annotation, "__args__", ())
                and str in getattr(annotation, "__args__", ())
            ):
                if not isinstance(value, str):
                    data[field_name] = str(value)
        return data

    def model_post_init(self, __context: Any) -> None:
        """从旧版 scratchpad 迁移核心字段到显式字段（向后兼容）。

        迁移时对 List[str] 字段做元素级 str 转换——旧会话存的 int ID 直接
        object.__setattr__ 会绕过 _coerce_string_fields validator，序列化时报警告。
        """
        _list_str_fields = {"tools_used", "skills_used", "used_memories"}
        for key in (
            "plan", "plan_origin", "plan_incomplete", "done", "tool_calls",
            "tool_calls_log", "tools_used", "thinking_logs", "generated_images",
            "history_summary", "parallel_groups", "skills_used", "used_memories",
            "total_tokens", "input_tokens", "cache_read_tokens", "cache_creation_tokens",
        ):
            if key in self.scratchpad:
                val = self.scratchpad.pop(key)
                if key in _list_str_fields and isinstance(val, list):
                    val = [str(x) if x is not None else "" for x in val]
                elif key == "history_summary" and val is not None and not isinstance(val, str):
                    val = str(val)
                object.__setattr__(self, key, val)


NodeFunc = Callable[[SynapseState], Union[Awaitable[Optional[SynapseState]], Optional[SynapseState]]]
RouterFunc = Callable[[SynapseState], Union[Awaitable[Optional[str]], Optional[str]]]
HookFunc = Callable[[str, SynapseState], Any]


class _NodeSpec:
    __slots__ = ("func", "max_retries", "compress")

    def __init__(self, func: NodeFunc, max_retries: int, compress: bool) -> None:
        self.func = func
        self.max_retries = max_retries
        self.compress = compress


class SynapseGraph:
    """图调度引擎：注册节点/路由/静态边，以主循环驱动 State 流转。

    内核层不感知任何 LLM / 工具概念；扩展能力全部由外层通过节点与依赖注入提供。
    运行时只读注册表、无 per-run 可变状态，多实例可经 ``asyncio.gather`` 并发运行。
    """

    def __init__(
        self,
        state_schema: Type[BaseModel] = SynapseState,
        *,
        compressor: Optional["ContextCompressor"] = None,
        checkpoint_saver: Optional["BaseCheckpointSaver"] = None,
        retry_base_delay: float = 0.1,
        retry_max_delay: float = 3.0,
    ) -> None:
        self.state_schema = state_schema
        self._compressor = compressor
        self._checkpoint_saver = checkpoint_saver  # 传入后每节点结束自动落盘
        self._retry_base_delay = retry_base_delay
        self._retry_max_delay = retry_max_delay
        self._nodes: Dict[str, _NodeSpec] = {}
        self._edges: Dict[str, str] = {}
        self._routers: Dict[str, RouterFunc] = {}
        self._start_hooks: list[HookFunc] = []
        self._end_hooks: list[HookFunc] = []
        self._entry_point: Optional[str] = None

    # ---------- 注册 API ----------

    def add_node(self, name: str, func: NodeFunc, *, max_retries: int = 0, compress: bool = False) -> NodeFunc:
        """注册节点。max_retries>0 时启用失败退避重试；compress=True 时进入前先裁剪上下文。"""
        if not callable(func):
            raise TypeError(f"Node '{name}' must be callable, got {type(func).__name__}")
        if max_retries < 0:
            raise ValueError(f"Node '{name}' max_retries must be >= 0")
        if name in self._nodes:
            raise SynapseError(f"Node '{name}' is already registered")
        self._nodes[name] = _NodeSpec(func, max_retries, compress)
        return func

    def node(self, name: str, *, max_retries: int = 0, compress: bool = False):
        """装饰器形式的 add_node：``@app.node("llm_reason")``。"""

        def decorator(func: NodeFunc) -> NodeFunc:
            return self.add_node(name, func, max_retries=max_retries, compress=compress)

        return decorator

    def add_router(self, source: str, func: RouterFunc) -> RouterFunc:
        """为 source 节点挂载条件路由（突触）：router(state) -> 下一节点名 | None | __END__。"""
        self._require_node(source)
        if source in self._routers:
            raise SynapseError(f"Router for node '{source}' is already registered")
        self._routers[source] = func
        return func

    def router(self, source: str):
        """装饰器形式的 add_router：``@app.router("llm_reason")``。"""

        def decorator(func: RouterFunc) -> RouterFunc:
            return self.add_router(source, func)

        return decorator

    def add_edge(self, source: str, target: str) -> "SynapseGraph":
        """添加静态边 source -> target。"""
        self._require_node(source)
        self._require_node(target)
        if source in self._edges:
            raise EdgeConflictError(
                f"Node '{source}' already has a static edge to '{self._edges[source]}'"
            )
        self._edges[source] = target
        return self

    def set_entry_point(self, name: str) -> "SynapseGraph":
        """指定初始入口节点。"""
        self._require_node(name)
        self._entry_point = name
        return self

    def add_hook(self, kind: str, func: HookFunc) -> HookFunc:
        """注册钩子，kind ∈ {on_node_start, on_node_end}，用于日志或 Checkpointing。

        契约：钩子属**可观测组件**，不得打断主流程——``run()`` 对钩子异常做隔离
        （记日志后继续），因此钩子内失败不会带崩 Agent；相应地，钩子也不得承担
        任何「必须成功」的业务逻辑（如审批），那类职责应放在节点里。
        """
        if kind == "on_node_start":
            self._start_hooks.append(func)
        elif kind == "on_node_end":
            self._end_hooks.append(func)
        else:
            raise ValueError(f"Unknown hook kind: {kind!r}")
        return func

    def on_node_start(self, func: HookFunc) -> HookFunc:
        """节点执行前钩子（装饰器）。"""
        return self.add_hook("on_node_start", func)

    def on_node_end(self, func: HookFunc) -> HookFunc:
        """节点执行后钩子（装饰器）。"""
        return self.add_hook("on_node_end", func)

    def remove_hook(self, kind: str, func: HookFunc) -> bool:
        """移除已注册钩子（``add_hook`` 的逆操作），返回是否命中。

        观察者（tracer / ledger 等）detach 时必须真正摘掉钩子：否则对**同一张图**
        反复 attach/detach 会让同一钩子重复入列，每个节点被消费多次（重复记账、
        重复输出）。按对象身份（``is``）比对移除，不影响其它观察者。
        """
        if kind == "on_node_start":
            before = len(self._start_hooks)
            self._start_hooks = [h for h in self._start_hooks if h is not func]
            return len(self._start_hooks) != before
        if kind == "on_node_end":
            before = len(self._end_hooks)
            self._end_hooks = [h for h in self._end_hooks if h is not func]
            return len(self._end_hooks) != before
        raise ValueError(f"Unknown hook kind: {kind!r}")

    # ---------- 主执行循环 ----------

    async def run(
        self,
        state: Union[SynapseState, Dict[str, Any]],
        *,
        resume_from: Optional[str] = None,
    ) -> SynapseState:
        """从入口（或 ``resume_from`` 指定节点）执行，直至 __END__ / 无跳转边，
        或触发 MaxStepsExceededError / 挂起（InterruptSignal 捕获后返回挂起态）。

        挂起语义：状态（含 scratchpad['_interrupt'] 标记与恢复点 next_node）
        经 checkpoint_saver 落盘，调用方展示审批后 ``await app.resume(...)`` 继续。
        """
        if self._entry_point is None:
            raise SynapseError("Entry point not set — call set_entry_point(name) before run()")
        state = self._coerce_state(state)
        current = resume_from or self._entry_point
        while True:
            # 防死循环：每轮开始前检查
            if state.max_steps > 0 and state.step_count >= state.max_steps:
                raise MaxStepsExceededError(step_count=state.step_count, max_steps=state.max_steps)
            if state.deadline_ts is not None and time.monotonic() >= state.deadline_ts:
                raise MaxStepsExceededError(
                    step_count=state.step_count, max_steps=state.max_steps,
                    reason="wall_clock_deadline")
            state.next_node = current
            observer = checkpoint_observer.get()
            if observer is not None:
                if await observer(self, state, "before_node") is False:
                    return state
            for hook in self._start_hooks:
                try:
                    await self._maybe_await(hook(current, state))
                except Exception as exc:  # noqa: BLE001 - 观测钩子异常隔离：不得带崩业务 run
                    logger.exception("on_node_start hook '%s' failed (isolated): %s",
                                     getattr(hook, "__name__", hook), exc)
            try:
                state = await self._execute_node(current, state)
            except InterruptSignal as sig:
                # HITL 挂起：当前节点未完成，恢复点 = 当前节点（resume 后重跑）
                state.scratchpad[INTERRUPT_KEY] = {
                    "task": sig.task,
                    "payload": sig.payload,
                    "node": current,
                    "requested_at": _now_iso(),
                    "approval_id": uuid4().hex,
                }
                state.next_node = current
                if self._checkpoint_saver is not None:
                    await self._checkpoint_saver.save(state.thread_id, state)
                if observer is not None:
                    await observer(self, state, "interrupted")
                return state
            state.step_count += 1
            try:
                nxt = await self._route(current, state)
            except Exception as exc:  # noqa: BLE001 - 路由异常不得带崩整个 run
                # 路由器（决策函数）抛错与节点失败同构：写入 state.error 优雅收尾，
                # 由调用方（_finalize / 错误路由）消化。此前裸抛会让一次路由 bug
                # 炸掉整轮已完成的节点工作（checkpoint 已逐步落盘，但 reply 全无）。
                state.error = f"[router:{current}] {type(exc).__name__}: {exc}"
                logger.exception("Router for node '%s' failed; ending run with error", current)
                nxt = None
            state.next_node = None if nxt is None or nxt == END else nxt
            # Checkpoint 先于 end_hooks 落盘：save() 完成本节点唯一一次深拷贝，
            # end 钩子（rollback 快照等）经 saver.peek() 复用该副本，避免每节点
            # 深拷贝 ×2。end 钩子均为只读观测者（tracer/ledger/rollback），不修改
            # state，故先后顺序不影响观测语义；InterruptSignal 路径保持原序。
            if self._checkpoint_saver is not None:
                await self._checkpoint_saver.save(state.thread_id, state)
            for hook in self._end_hooks:
                try:
                    await self._maybe_await(hook(current, state))
                except Exception as exc:  # noqa: BLE001 - 观测钩子异常隔离：不得带崩业务 run
                    logger.exception("on_node_end hook '%s' failed (isolated): %s",
                                     getattr(hook, "__name__", hook), exc)
            if observer is not None:
                await observer(self, state, "after_node")
            if state.next_node is None:
                return state
            current = state.next_node

    async def interrupt(
        self,
        state: SynapseState,
        *,
        task: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        """在节点/路由内调用以挂起当前节点：抛出 InterruptSignal，主循环捕获后落盘。

        ::

            @app.node("approval")
            async def approval(state):
                await app.interrupt(state, task="tool_approval", payload={"tool_call": ...})
        """
        raise InterruptSignal(task=task, payload=payload or {}, thread_id=state.thread_id)

    async def resume(
        self,
        state: Union[SynapseState, str],
        *,
        decision: str = "approve",
        note: Optional[str] = None,
    ) -> SynapseState:
        """从挂起点恢复图流转（HITL 审批回执）。

        - ``state``：挂起的 SynapseState，或 thread_id（从 checkpoint_saver 读取）；
        - ``decision``：``"approve"`` 放行 / ``"reject"`` 拒绝（节点可据此处理）/ 其他值视为带修正意见的放行；
        - ``note``：人类输入的修正意见，写入 ``scratchpad['human_decision']``。

        恢复后从挂起节点重跑，该节点读到 human_decision 后消费决策并继续。
        """
        if isinstance(state, str):
            if self._checkpoint_saver is None:
                raise SynapseError("按 thread_id 恢复需要构造时传入 checkpoint_saver")
            loaded = await self._checkpoint_saver.load(state)
            if loaded is None:
                raise SynapseError(f"thread '{state}' 无挂起 checkpoint")
            state = loaded
        interrupt = state.scratchpad.get(INTERRUPT_KEY)
        if interrupt is None:
            raise SynapseError("该状态未挂起（scratchpad 无 _interrupt 标记）")
        resume_from = state.next_node or interrupt.get("node")
        state.scratchpad[HUMAN_DECISION_KEY] = {
            "action": decision,
            "note": note,
            "task": interrupt.get("task"),
            "decided_at": _now_iso(),
        }
        state.scratchpad.pop(INTERRUPT_KEY, None)
        state.next_node = None
        return await self.run(state, resume_from=resume_from)

    # ---------- 内部实现 ----------

    async def _execute_node(self, name: str, state: SynapseState) -> SynapseState:
        spec = self._nodes.get(name)
        if spec is None:
            # 入口 / 静态边 / 路由目标 / resume_from 都可能指向未注册节点：统一抛
            # NodeNotFoundError（与 _route 一致），而非裸 KeyError 泄漏内部字典。
            raise NodeNotFoundError(
                f"Node '{name}' is not registered "
                f"(registered: {sorted(self._nodes) or 'none'})")
        current = state
        if spec.compress and self._compressor is not None:
            current = await self._compressor(current)
        for attempt in range(spec.max_retries + 1):
            # 重试状态隔离（2026-09-11）：节点常在抛异常**之前**已原地改写 current
            # （追加 assistant 消息、置 tool_calls、累加 scratchpad 计数器、写
            # last_usage 等）。若直接重跑下一次 attempt，会带着上一次的半成品状态
            # → 消息重复 / 计数翻倍 / 工具调用残留，重试反而放大污染。
            # 本次失败后还会重试时必须预先备份，失败后才复制已无法撤销原地改写。
            snapshot = (current.model_copy(deep=True)
                        if attempt < spec.max_retries else None)
            try:
                result = spec.func(current)
                if inspect.isawaitable(result):
                    result = await result
                if result is None:
                    return current
                if not isinstance(result, SynapseState):
                    raise InvalidNodeResultError(
                        f"Node '{name}' returned {type(result).__name__}, "
                        f"expected SynapseState (or None to keep current state)")
                return result
            except InterruptSignal:
                raise  # HITL 挂起信号穿透：不重试、不吞掉
            except InvalidNodeResultError:
                raise  # 契约违约是编程错误：不重试、不降级成 state.error
            except NonRetryableError as exc:
                # 不可重试：直接落错误路径，不浪费重试次数
                current.error = f"[{name}] {type(exc).__name__}: {exc}"
                logger.error("Node '%s' failed (non-retryable): %s", name, exc)
                return current
            except Exception as exc:
                if attempt >= spec.max_retries:
                    # 重试耗尽：错误写入 state.error，交由路由 / 安全节点处理
                    current.error = f"[{name}] {type(exc).__name__}: {exc}"
                    logger.error("Node '%s' failed after %d retries: %s", name, spec.max_retries, exc)
                    return current
                delay = min(self._retry_base_delay * (2**attempt), self._retry_max_delay)
                logger.warning(
                    "Node '%s' attempt %d/%d failed (%s: %s); retrying in %.3fs",
                    name, attempt + 1, spec.max_retries, type(exc).__name__, exc, delay,
                )
                # 回滚到本次 attempt 开始前的状态，抹除半成品副作用后再退避重试
                if snapshot is not None:
                    current = snapshot
                await asyncio.sleep(delay)

    async def _route(self, name: str, state: SynapseState) -> Optional[str]:
        router = self._routers.get(name)
        if router is not None:
            nxt = router(state)
            if inspect.isawaitable(nxt):
                nxt = await nxt
            # 契约校验：router 必须返回节点名 / None / __END__。返回 dict 等会在
            # 下方 ``nxt not in self._nodes`` 崩成 unhashable TypeError，崩点不指向
            # 根因——就地指名违约的路由器。
            if nxt is not None and not isinstance(nxt, str):
                raise InvalidNodeResultError(
                    f"Router for node '{name}' returned {type(nxt).__name__}, "
                    f"expected node name (str), None, or '__END__'")
        else:
            nxt = self._edges.get(name)
        pad = getattr(state, "scratchpad", None)
        if pad:
            # 写类内核工具注入：一次性 _force_next（graph_goto）优先；
            # _route_overrides（graph_add_correction）按当前节点匹配、逐次消耗。
            # 未写入时 nxt 保持路由器原决策，主 API 路径零变化。
            forced = pad.get("_force_next")
            if forced:
                pad["_force_next"] = None
                nxt = forced
            else:
                for _rule in pad.get("_route_overrides") or []:
                    if _rule.get("at") == name and _rule.get("times", 0) > 0:
                        _rule["times"] -= 1
                        nxt = _rule.get("to", nxt)
                        break
        if nxt is not None and nxt != END and nxt not in self._nodes:
            raise NodeNotFoundError(f"Node '{name}' routed to unknown node '{nxt}'")
        return nxt

    def _require_node(self, name: str) -> None:
        if name not in self._nodes:
            raise NodeNotFoundError(f"Node '{name}' is not registered")

    def _coerce_state(self, state: Union[SynapseState, Dict[str, Any]]) -> SynapseState:
        if isinstance(state, self.state_schema):
            return state
        if isinstance(state, dict):
            return self.state_schema.model_validate(state)
        raise TypeError(
            f"state must be a {self.state_schema.__name__} instance or dict, got {type(state).__name__}"
        )

    @staticmethod
    async def _maybe_await(result: Any) -> None:
        if inspect.isawaitable(result):
            await result


# ============================================================================
# 第 2 层：工具与接口抽象层（Abstractions & Registry）
# ============================================================================


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")
