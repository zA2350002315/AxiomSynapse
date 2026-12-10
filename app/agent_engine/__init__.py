"""agent_engine.py — 把 AxiomSynapse 组装为「真实工具 Agent」服务端引擎。

LLM（DeepSeek 原生 function calling） + ToolRegistry（MCP 外部工具） + HITL 审批
跑在 SynapseGraph 上：``llm_node → (敏感→approval) tool_node → llm_node → final``。

- 工具经 OpenAI 兼容 ``tools`` 参数结构化注册，模型返回 ``tool_calls`` 直接执行，
  全程无文本 JSON 解析（转义/混合文本/花括号问题从源头消失）；
- 工具成功/失败结果以 ``role=tool`` + ``tool_call_id`` 回填，由 LLM 自愈或收尾；
- 写类敏感工具先经 ``HumanApprovalNode`` 挂起，前端审批后 ``resume`` 继续；
- 多轮会话按 thread_id 保存在内存（可平滑切换任意 CheckpointSaver）；
- 引擎与 Web/CLI 解耦：返回纯 dict（reply / pending / error），上层自由渲染。
"""
from __future__ import annotations
from app.config import get_config
from app.state_schema import (
    sp,
    KEY_DEFERRED_CALLS,
    KEY_PENDING_APPROVAL_NODE,
    KEY_PROGRAM_CALL_PENDING,
)
from app.errors import (
    SynapseError, TransientError, PermanentError, StateError,
    ErrorContext, classify_error, is_retryable, log_error,
    make_error_response, transient_error, permanent_error, state_error,
)

import asyncio
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from collections import OrderedDict, deque
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("synapse_agent.agent_engine")

from app.models_config import configured_default_model  # 蒸馏兜底模型：用户设定的可用默认

from app.storage import db_path as _db_path

# 会话持久化默认库（统一经 app.storage 解析，SA_CHECKPOINT_DB 可覆盖）
_DEFAULT_CHECKPOINT_DB = str(_db_path("checkpoint"))

from synapse_agent import (
    BaseLLMAdapter,  # 仅类型注解用（__init__ 的 llm_adapter 参数；get_type_hints 需要）
    BaseMemoryStore,  # 持久化接口抽象（2026-09-02 专项重构：记忆存储依赖倒置）
    CoTProcessor,
    DeepSeekAdapter,
    GraphTracer,
    HumanApprovalNode,
    LLMRouter,
    MaxStepsExceededError,
    MemoryCheckpointSaver,
    SQLiteCheckpointSaver,
    SynapseError,
    SynapseGraph,
    SynapseState,
    ToolRegistry,
    ToolResult,
)
from synapse_agent.keys import (
    ENGINE_WARNS_KEY, INTERRUPT_KEY, LAST_MODEL_KEY, LAST_TOOL_CALL_KEY,
    LAST_USAGE_KEY, NODE_DETAIL_KEY, TOOL_CALL_KEY,
)
from app.mcp_adapter import MCPToolAdapter
from app.mcp_servers import build_adapters, load_env
from app.memory_store import MemoryStore, TRUSTED_SOURCES
from app.transcript_store import TranscriptStore
from app.builtin_tools import extract_image_urls  # 生图结果链接收集（builtin_tools re-export自 image_backends）
from app.ledger import GraphLedger  # 编译范式成本账本（订阅图钩子，零侵入）
from app.hitl_config import load_hitl, VALID_MODES
from app import skills_lib  # SKILL.md 技能库（L0 索引 / L1 加载，渐进式）
from app import artifacts  # 产物登记册：终回复代码块采集
from app.agent_engine.program_mixin import ProgramMixin
from app.agent_engine.session_mixin import SessionMixin
from app.agent_engine.tools_mixin import ToolsMixin
from app.agent_engine.guard_mixin import GuardMixin
from app.agent_engine.memory_mixin import MemoryMixin

from app.agent_engine.run_mixin import RunMixin
from app.agent_engine.finalize_mixin import FinalizeMixin
from app.agent_engine.settings_mixin import SettingsMixin
from app.agent_engine.approval_mixin import ApprovalMixin
from app.agent_engine.adapter_mixin import AdapterMixin

# 向后兼容 re-export：这三个名字仅被 FinalizeMixin._finalize 使用，已下移到
# finalize_mixin；此处保留模块级属性，保证 monkeypatch.setattr(ae, "_reg_code_artifacts", ...)
# 等既有外部访问不破坏。
from app.agent_engine.finalize_mixin import (  # noqa: F401
    _reg_code_artifacts,
    _prompts_version,
    _CODE_BLOCK_RE,
)



from app.structured import (
    StructuredOutputError,
    ToolContext,
    validate_json,
    with_context,
)  # 结构化输出校验 + 依赖注入（对标 Pydantic AI）
from pydantic import BaseModel, Field
from app.write_ops import (  # 写/查询判定单一真源
    is_query_request as _is_query_request,
    is_write_action as _is_write_action,
)

# 默认敏感（写类）工具：触发人类审批
DEFAULT_SENSITIVE = {
    # 2026-09-07：修正——write_file/create_directory/move_file/tavily_crawl 是
    # filesystem/tavily MCP 真实工具。只移除确实不存在的 rename_file/copy_file/
    # create_repository/create_issue/create_or_update_file/push_files。
    "write_file", "edit_file", "create_directory", "delete_file", "move_file",
    "tavily_crawl", "db_execute", "code_exec", "a2a_delegate", "parallel_delegate",
    "powershell",  # 任意本机命令执行（比 code_exec 更强大，default 模式须人工审批）
    # 技能加载/执行：技能本质是外部不可信内容（Snyk ToxicSkills：13.4% 关键级缺陷），
    # default 模式下加载/执行前须人工确认；full 模式用户自担。
    "load_skill", "run_skill_script",
}

# 强制人工审批：定义已下移到 app.graph_runtime（消除 graph_runtime 对本层的向上延迟导入）。
# 此处保留 re-export，保证 ``from app.agent_engine import FORCE_APPROVE`` 向后兼容。
from app.graph_runtime import FORCE_APPROVE  # noqa: F401  (re-export)

from app.tools_builtin import (
    _SPECIFIC_UNIT,
    _PATH_PAT,
    HALLUCINATION_NUDGE,
    _asserts_specifics,
    _STATE_CHANGE_VERBS,
    _has_state_change_verb,
    _REFUSAL_PHRASES,
    REFUSAL_NUDGE,
    _is_refusal,
    _session_used_tools,
    _last_user_text,
    SUMMARY_PROMPT,
    task_create,
    task_status,
    task_progress,
    task_resume,
    task_done,
    list_skills,
    find_skill,
    load_skill,
    read_skill_file,
    run_skill_script,
    session_info,
    graph_inspect,
    cost_here,
    program_inspect,
    graph_goto,
    graph_add_correction,
    materialize_now,
    restore_to,
    state_get,
    state_set,
    state_diff,
    budget_status,
    program_call,
    _HTTP_MAX_BYTES,
    PLANNER_PROMPT,
    PlannerOutput,
    _offload_tool_output,
    estimate_tokens,
    register_builtin_tools,  # 内建工具注册收敛（2026-09-02 专项重构：不再逐一 import 具体工具）
)
from app import session_io
# 语义循环检测常量与辅助函数（graph_runtime 不反向依赖本模块 → 无循环导入）
from app.graph_runtime import (
    build_graph,
    _SEM_SIM_WINDOW, _SEM_SIM_FLOOR, _SEM_LOCK_N,
    _is_retrieval_tool as _is_retrieval_like_sem,
)

# 统一步数上限（2026-09-22 安全止血：消除四处硬编码 12/30/40/60 不一致）。
# 单一真源在 app.config.runtime.get_max_steps()：读 runtime_settings.json，缺失回退 0（不限）。
# 子代理原硬编码 12~30 步过早熔断是 bug——主/子代理统一默认值，子代理仍可经
# AgentWorker(max_steps=...) 显式覆盖。
from app.config.runtime import get_max_steps as _get_max_steps
DEFAULT_MAX_STEPS = _get_max_steps()
DEFAULT_SUBAGENT_MAX_STEPS = DEFAULT_MAX_STEPS


class ToolAgent(ProgramMixin, SessionMixin, ToolsMixin, GuardMixin, MemoryMixin,
                RunMixin, FinalizeMixin, SettingsMixin, ApprovalMixin, AdapterMixin):
    """真实工具 Agent：连接 MCP Servers → 注册工具 → 组装图 → run/resume 多轮会话。"""


    def __init__(
        self,
        env: Optional[Dict[str, str]] = None,
        *,
        which: str = "all",
        # 默认模型不再硬编码：None = 未指定，由调用方（server 侧）从 models.json 的
        # default_model 解析后传入，或由会话请求显式指定。避免"配置改了却仍走内置模型"。
        model: Optional[str] = None,
        mode: str = "code",
        base_url: str = "https://api.deepseek.com/v1",
        api_key: Optional[str] = None,
        sensitive_tools: Optional[set] = None,
        hitl_mode: str = "default",
        active_groups: Optional[List[str]] = None,
        max_tool_result_chars: int = 0,  # 0 表示完整保留工具输出
        max_context_tokens: int = 24000,
        max_steps: int = DEFAULT_MAX_STEPS,
        max_empty_yields: int = 0,  # 0 表示不因空结果次数强制收尾
        enable_planning: bool = True,
        scene_hint: Optional[str] = None,  # 场景提示（人脑系统1/2）："dialogue"=跳过规划 / "task"=强制规划 / None=LLM 自适应判断
        enable_verification: bool = True,
        max_verifications: int = 0,
        echo: bool = True,
        llm_adapter: Optional[BaseLLMAdapter] = None,
        memory_path: Optional[str] = None,
        memory: Optional[BaseMemoryStore] = None,  # 依赖倒置：只依赖核心库记忆抽象，具体实现可注入
        checkpoint_path: Optional[str] = None,
    ) -> None:
        # 纯重构（2026-09-22）：原 ~370 行上帝构造函数拆为职责单一的私有初始化方法，
        # 按与原来逐字一致的顺序调用；属性名/默认值/条件判断均不变。
        self._init_config(
            env=env, model=model, hitl_mode=hitl_mode,
            sensitive_tools=sensitive_tools, active_groups=active_groups,
            max_tool_result_chars=max_tool_result_chars,
            max_context_tokens=max_context_tokens, max_steps=max_steps,
            max_empty_yields=max_empty_yields, enable_planning=enable_planning,
            scene_hint=scene_hint, enable_verification=enable_verification,
            max_verifications=max_verifications,
        )
        self._init_memory(memory=memory, memory_path=memory_path)
        self._init_embedding()
        self._init_transcripts(memory_path=memory_path)
        self._init_tools()
        self._init_router(model=model, api_key=api_key, base_url=base_url,
                          llm_adapter=llm_adapter)
        self._init_contextvars()
        self._init_adapter_state()
        self._init_locks()
        self._init_graph_state()
        self._init_saver(checkpoint_path=checkpoint_path)
        self._init_background_tasks()
        self._init_observability(echo=echo)
        self._init_services()

    def _init_services(self) -> None:
        """显式装配各领域协作服务（组合优于继承：每个服务显式注入 agent 协作对象）。"""
        from app.agent_engine.services import (
            AdapterService,
            ApprovalService,
            GuardService,
            MemoryService,
            ProgramExecutionService,
            ProgramRegistryService,
            SessionService,
            ToolCatalogService,
        )
        self._program_registry_service = ProgramRegistryService(self)
        self._program_execution_service = ProgramExecutionService(self)
        self._adapter_service = AdapterService(self)
        self._approval_service = ApprovalService(self)
        self._guard_service = GuardService(self)
        self._session_service = SessionService(self)
        self._memory_service = MemoryService(self)
        self._tool_catalog_service = ToolCatalogService(self)

    # —— 配置 / 运行期计数器（原 __init__ 第 1 段）——
    def _init_config(
        self,
        *,
        env: Optional[Dict[str, str]],
        model: Optional[str],
        hitl_mode: str,
        sensitive_tools: Optional[set],
        active_groups: Optional[List[str]],
        max_tool_result_chars: int,
        max_context_tokens: int,
        max_steps: int,
        max_empty_yields: int,
        enable_planning: bool,
        scene_hint: Optional[str],
        enable_verification: bool,
        max_verifications: int,
    ) -> None:
        self._env = env if env is not None else load_env()
        self.model = model
        self.max_empty_yields = max_empty_yields  # 连续无产出（超时/空返回）达此值即收尾
        self.max_steps = max_steps  # 图执行步数熔断上限（防死循环；复杂任务可调大）
        # U1/U3: 路由自适应阈值——llm→tool 连续失败达此数 → 改走 planner 重规划（而非永远回 llm）
        self.router_fail_threshold = 3
        self.max_replans = 2  # 单轮强制重规划上限（防重规划死循环）
        # 探索收编阈值：本轮读/检索类成功调用达到这些节点时，提示把剩余探索
        # 打包成 parallel_delegate 子代理任务（SA_EXPLORE_NUDGE 覆盖首个阈值，0=关闭）
        _en = int(get_config().graph.explore_nudge)
        self._explore_nudge_at = (_en, _en * 2) if _en > 0 else ()
        self.enable_planning = enable_planning  # 规划节点（Plan-and-Execute）；脚本化测试可关
        self.scene_hint = scene_hint  # 场景提示（系统1/2）：dialogue 跳过规划 / task 强制规划 / None 自适应
        self.enable_verification = enable_verification  # U2: tool 产出客观验证门（verify-then-commit）
        self.max_verifications = max_verifications  # 0 表示验证失败后继续修正
        # —— 程序路由前置——
        # 已验收程序按任务路由；新任务首轮走普通 Agent，结束后自动收录成功轨迹。
        # 运行时经 set_program_routing() 切换；默认开启，SA_PROGRAM__PROGRAM_ROUTING=0 可关闭。
        self.enable_program_routing = get_config().program.program_routing
        # LLM 编译器路径保留给显式生产调用；普通聊天的自动收录不额外编译或重放工具。
        self.enable_auto_compile = get_config().program.auto_compile
        self._ac_attempts: Dict[str, int] = {}     # thread_id -> 已自动生产尝试次数
        self._ac_max_per_thread = 2                # 单会话自动生产上限（防反复烧编译成本）
        self._programs: Dict[str, Any] = {}        # id -> ProgramArtifact（路由匹配用，内存态）
        self._routable_programs: set = set()       # 过验收门、可被自动路由命中的程序 id
        # 验收门（Gap 3）：默认 fail-closed——自动路由只放行过确定性验收的程序；
        # 显式 @program <id> 直呼不受限。开发期可设 SA_PROGRAM_REQUIRE_ACCEPTANCE=0 关闭。
        self._require_program_acceptance = os.environ.get(
            "SA_PROGRAM_REQUIRE_ACCEPTANCE", "1") == "1"
        # 注：曾有实例级 _program_run / _in_program_run / _baseline_pid（程序运行上下文），
        # 2026-09-11 并发修复后一律经 _run_impl 参数传递——实例级副本会被并发会话读到。
        self._verify_hooks: Dict[str, Any] = {}  # U2: 工具专属客观校验钩子（name → fn(text)->str|None）
        # None=默认敏感名单；空集=全部放行（eval 受控环境用）；非空=自定义名单
        self.sensitive = sensitive_tools if sensitive_tools is not None else set(DEFAULT_SENSITIVE)
        # HITL 审批模式：default=仅敏感工具审批 / full=全免审批 / strict=全部审批（前端可切换）
        self.hitl_mode = hitl_mode if hitl_mode in VALID_MODES else load_hitl()
        # 按需加载：None/空 = 全量注入；否则每轮只注入 active_groups 组的工具 schema。
        # 默认只注入核心工具组（local/filesystem/tavily/context7），其他组通过 enable_tool_group 按需激活。
        # 显著减少每轮注入的工具 schema 体积（159→核心组几十个），提高前缀缓存命中率，
        # 减轻弱模型被大量工具淹没导致的误选。_catalog_prompt 仍展示全部组（稳定前缀）。
        # 用户在前端关闭/开启某组时经 /api/groups 落盘，该选择跨重启保持。
        if active_groups is not None:
            self.active_groups = set(active_groups) if active_groups else None
        else:
            self.active_groups = set(self.DEFAULT_ACTIVE_GROUPS)
        self.max_tool_result_chars = max_tool_result_chars
        self.max_context_tokens = max_context_tokens  # LLM 调用前 token 预算（超限触发渐进压缩）
        self._tool_stop_locks: Dict[str, str] = {}  # 失败止损硬锁：per-thread 隔离（thread_id → 锁定的工具名）
        # 命令熔断滑动窗口（per-thread → action → deque）：**运行时瞬态，不入 state**——
        # deque 无法被 pydantic 序列化，曾存 scratchpad 致 checkpoint save 崩
        # （PydanticSerializationError: collections.deque）；与 _tool_stop_locks 同构归实例。
        self._cmd_fail_windows: Dict[str, Dict[str, deque]] = {}
        # 工具结果短 TTL 缓存：同工具+同参数的只读调用在 TTL 内直接回缓存（砍重复回读空转轮）。
        # TTL 默认 30s（SA_TOOL_CACHE_TTL 覆盖，0=关闭）；缓存逻辑在 graph_runtime.tool_node。
        # LRU 工具缓存（2026-09-02 审计修复：原为"满 400 一把梭 clear"——命中率脉冲式
        # 归零；改 OrderedDict 淘汰最旧 + 命中挪尾，容量内持续保温）
        self._tool_cache: "OrderedDict[str, Any]" = OrderedDict()  # {key: (expire_ts, ToolResult)}
        self._tool_cache_ttl = float(get_config().tools.tool_cache_ttl)

    # —— 长期记忆（记忆即决策）：Agent 主动 remember() 写入，检索注入，反馈分驱动遗忘 ——
    def _init_memory(self, *, memory: Optional[BaseMemoryStore],
                     memory_path: Optional[str]) -> None:
        self._memory = memory if memory is not None else MemoryStore(memory_path)

    # —— 语义检索装配（M5 混合检索）：fastembed 进程内优先 / Ollama 兜底，不可用自动旁路 ——
    def _init_embedding(self) -> None:
        try:
            from app.embed_client import make_embed_fn
            _fn = make_embed_fn()
            if _fn:
                self._memory.set_embed_fn(_fn)

                def _embed_boot(_fn=_fn):
                    """后台：模型加载（首次 1~3s）不卡首次检索；加载完预热存量向量
                    （facts+scenes 全量补嵌，766 条 scenes 一次到位，否则检索自愈
                    每轮 10 条要几十轮才补完——2026-09-05 P3）。"""
                    try:
                        _fn.preload()
                    except Exception:  # noqa: BLE001 - 预载失败运行时冷却重试
                        pass
                    warm = getattr(self._memory, "warmup_vectors", None)
                    if warm:
                        try:
                            warm()
                        except Exception:  # noqa: BLE001 - 预热失败不阻塞启动
                            pass

                threading.Thread(target=_embed_boot, daemon=True,
                                 name="embed-boot").start()
        except Exception:  # noqa: BLE001 - 装配失败退回纯 FTS5
            pass

    # —— 超级进化记忆 · 第 1 层：原文存档（transcripts.db，FTS5 全文检索）——
    def _init_transcripts(self, *, memory_path: Optional[str]) -> None:
        # SA_TRANSCRIPTS_DB（体验副本/隔离实例用）优先——否则副本会共用主实例的原文存档
        _tr_env = os.environ.get("SA_TRANSCRIPTS_DB")
        if _tr_env:
            _tr_path: Optional[str] = _tr_env
        elif memory_path:
            _tr_path = os.path.join(os.path.dirname(str(memory_path)) or ".", "transcripts.db")
        else:
            _tr_path = None  # 交给 TranscriptStore 走 config.storage.transcripts_db
        self._transcripts = TranscriptStore(_tr_path)

    # —— 工具注册：registry 建立 + 内建/记忆/技能/任务/ctx 工具注册（原 __init__ 第 3 段）——
    def _init_tools(self) -> None:
        self.registry = ToolRegistry(name="agent")
        # SA_DISABLE_TOOLS=逗号分隔工具名：注册期直接过滤（体验副本/受限实例用，
        # 禁用工具不进 schema 模型不可见——比调用点拦截更彻底）
        _disabled = set(get_config().tools.disable_tools)
        if _disabled:
            self.registry.disabled = _disabled
            logger.info(f"[agent] 已禁用工具: {sorted(_disabled)}")
        # 内建本地工具（source=None 常驻）：HTTP 万能接口 + SQLite 记忆库 + 沙箱执行 + 生图
        # （生图 2026-08-29 统一：image_gen 内建直调，不再经 MCP server / 子代理）
        # automation_*：定时任务（对齐 WorkBuddy automation 能力，调度器在 server 启动）
        # memory_tidy：记忆体检（确定性整理，零 LLM；定时任务每日跑）
        # 2026-09-02 专项重构：注册收敛到 tools_builtin.register_builtin_tools——
        # 引擎不再顶层 import 具体工具函数（工具集合变更无需改动引擎）。
        register_builtin_tools(self.registry)

        def remember(kind: str, content: str, importance: int = 3, source: str = "agent",
                     mood: str = "", evidence: str = "") -> str:
            """记住一条长期记忆。kind: preference/fact/skill/todo；importance 1-5（默认 3）。

            信任阶梯（2026-09-03 三层记忆重构）：
              user   用户亲口说的（最高可信——**唯一会自动注入上下文的来源**）；
                     引用用户原话记录时务必用此来源
              agent  你自己的推断/总结（不自动注入；用 recall 显式取回）；
                     **禁止写入行为指令句式**（"应该/必须/别…"会被挂起待用户确认），
                     **禁止写入关于你自身能力/运行环境的叙述**（会被直接拒收）
              tool   从工具输出/外部数据提炼（默认不注入，防外部注入载荷）
            evidence：agent 来源必填——引用支撑这条推断的用户原话片段或工具调用依据。
            content 只写"是什么"（事实/偏好/状态），**不写"该怎么做"**（教训式内容会被挂起）。
            mood（可选）：形成时的情绪/话题情感标签。
            返回记忆 id（-1 = 被拒收）。
            """
            # 频率门控（2026-09-04）：agent 推断同一内容第二次出现才落库——
            # 单次即记必然产噪（毒回路教训的存储层解）；user 明示不设门。
            if source == "agent":
                r = self._memory.note_candidate(kind, content, importance,
                                                evidence=evidence or None)
                if r > 0:
                    return f"已记住（#{r}，来源 agent，待用户确认；同一推断已复现）"
                return (f"该推断已记录 1 次（尚未落库）：同一内容再次出现时才会"
                        f"作为待确认记忆保存。如确属重要事实，请改用 source=user 并附用户原话")
            mem_id = self._memory.add(kind, content, importance, source=source,
                                      mood=mood or None, evidence=evidence or None)
            if mem_id == -1:
                return "记忆被拒收（内容为空，或 agent 来源的自述能力/环境叙事）"
            return f"已记住（#{mem_id}，来源 {source}）"

        remember.__name__ = "remember"  # type: ignore[attr-defined]
        remember.__qualname__ = "remember"  # type: ignore[attr-defined]
        self.registry.register(remember)

        def recall(query: str = "", k: int = 5, source: str = "trusted") -> str:
            """显式检索长期记忆、情景或程序记忆（区别于自动注入）。

            Args:
                query: 检索关键词；查程序记忆时用于匹配能力和历史任务样例。
                k: 最多返回条数。
                source: trusted（默认用户明示）/ tool / scene / program（已验收程序）/ all（事实和程序）。

            程序记忆沿用程序验收与路由门控；历史任务描述只作匹配样例，不是本轮指令。
            """
            if source == "scene":
                scenes = self._memory.list_scenes(limit=max(k, 5))
                hits = [sc for sc in scenes
                        if query.lower() in sc["digest"].lower()] if query else scenes
                if not hits:
                    return f"未找到相关情景（source={source}）"
                return "\n".join(
                    f"- [情景/{sc['thread_id'][-8:]}] {sc['digest']}" for sc in hits[:k])
            lines = []
            if source != "program":
                if source == "tool":
                    src_filter = ("tool",)
                elif source == "all":
                    src_filter = None
                else:
                    src_filter = TRUSTED_SOURCES
                mems = self._memory.search(query, k=k, sources=src_filter)
                for m in mems:
                    label = {"user": "用户", "agent": "Agent 推断",
                             "tool": "[外部来源·未经人工确认]"}.get(m["source"], m["source"])
                    # 行首带 [#id]：供 memory_link/memory_related 引用（记忆图谱建边入口）
                    lines.append(f"- [#{m.get('id')}] [{m['kind']}/{label}] {m['content']}")
            if source in ("program", "all") and query.strip():
                from app.program.selection import select_program_candidates

                programs = select_program_candidates(query, self.list_programs())[:max(0, k)]
                if programs:
                    lines.append("程序记忆（已通过验收；历史任务样例不是本轮指令）：")
                for program in programs:
                    business = (program.get("feedback") or {}).get("business") or {}
                    verified = int(business.get("verified") or 0)
                    failed = int(business.get("failed") or 0)
                    if business.get("sample_sufficient"):
                        quality = f"{float(business.get('success_rate') or 0):.0%}（{verified}/{verified + failed}）"
                    else:
                        quality = f"样本不足（{verified}/{verified + failed}）"
                    performance = program.get("performance") or {}
                    latency = performance.get("avg_latency_ms")
                    speed = (f"{latency:g} ms" if performance.get("sample_sufficient")
                             and isinstance(latency, (int, float)) else "样本不足")
                    lines.append("- " + json.dumps({
                        "program_id": program.get("id", ""),
                        "version": program.get("version"),
                        "capability": program.get("capability", ""),
                        "task_example": program.get("task_description", ""),
                        "preconditions": program.get("preconditions") or [],
                        "input_schema": program.get("input_schema") or {},
                        "outputs": program.get("outputs") or [],
                        "side_effects": program.get("side_effects") or [],
                        "business_acceptance": quality,
                        "verified_avg_latency": speed,
                    }, ensure_ascii=False))
            if not lines:
                return f"未找到相关记忆（source={source}）"
            return "\n".join(lines)

        recall.__name__ = "recall"  # type: ignore[attr-defined]
        recall.__qualname__ = "recall"  # type: ignore[attr-defined]
        self.registry.register(recall)

        def memory_link(from_id: int, to_id: int, relation: str = "related",
                        weight: float = 1.0) -> str:
            """给两条记忆建关联边（记忆图谱）。记忆 id 见 recall 输出的 [#id] 标签。
            relation: related(相关)/similar(相似)/conflicts(冲突)/supersedes(取代)，
            默认 related；weight 1.0。把相关记忆串成脉络后，memory_related 可沿图谱
            邻接召回。返回操作结果。
            """
            try:
                _ok = self._memory.link(int(from_id), int(to_id),
                                        relation=str(relation or "related")[:32],
                                        weight=float(weight or 1.0))
                return (f"已关联记忆 {from_id} ↔ {to_id}（{relation or 'related'}）"
                        if _ok else f"关联失败：记忆 {from_id} 与 {to_id} 相同，不能自关联")
            except Exception as exc:  # noqa: BLE001 - 工具失败返回诊断不抛错
                return f"关联失败：{type(exc).__name__}: {exc}"

        memory_link.__name__ = "memory_link"  # type: ignore[attr-defined]
        memory_link.__qualname__ = "memory_link"  # type: ignore[attr-defined]
        self.registry.register(memory_link)

        def memory_related(mem_id: int, k: int = 5) -> str:
            """查某记忆的邻接记忆（沿关联边展开图谱）。mem_id 见 recall 的 [#id]。
            返回邻接记忆的 id/类型/内容；无关联时提示可 memory_link 手动建边或
            等自动相似建链。用于理解记忆间的关系脉络。
            """
            try:
                rows = self._memory.related(int(mem_id), k=int(k) or 5)
            except Exception as exc:  # noqa: BLE001
                return f"查询失败：{type(exc).__name__}: {exc}"
            if not rows:
                return (f"记忆 {mem_id} 暂无关联边。可 memory_link 手动建边，"
                        f"或定期触发自动相似建链（rebuild_links）")
            return "\n".join(
                f"- [#{r['id']}] [{r['kind']}] {str(r.get('content'))[:100]}"
                for r in rows)

        memory_related.__name__ = "memory_related"  # type: ignore[attr-defined]
        memory_related.__qualname__ = "memory_related"  # type: ignore[attr-defined]
        self.registry.register(memory_related)

        # 技能系统工具（模块级函数，主/子 Agent 共用；见 list_skills/find_skill/load_skill）
        self.registry.register(list_skills)
        self.registry.register(find_skill)
        self.registry.register(load_skill)
        self.registry.register(read_skill_file)
        self.registry.register(run_skill_script)
        # 长程任务编排工具（multi-day：建任务/汇报/续跑）
        self.registry.register(task_create)
        self.registry.register(task_status)
        self.registry.register(task_progress)
        self.registry.register(task_resume)
        self.registry.register(task_done)

        # 依赖注入：会话级 ToolContext（每轮 run 更新 thread_id/model），session_info 工具演示注入
        self._tool_ctx = ToolContext(agent=self, env=self._env, started_at=time.time())
        self.registry.register(with_context(session_info, self._tool_ctx))
        # 内核自省只读工具（仅 DAG 内核使能：拓扑/成本/程序池，零副作用）
        self.registry.register(with_context(graph_inspect, self._tool_ctx))
        self.registry.register(with_context(cost_here, self._tool_ctx))
        self.registry.register(with_context(program_inspect, self._tool_ctx))
        # 内核写类工具（有界/留痕/可回滚，默认仅程序场景放开）
        self.registry.register(with_context(graph_goto, self._tool_ctx))
        self.registry.register(with_context(graph_add_correction, self._tool_ctx))
        self.registry.register(with_context(materialize_now, self._tool_ctx))
        self.registry.register(with_context(restore_to, self._tool_ctx))
        # 状态通道 + 预算（state_set 同门控写，其余只读）
        self.registry.register(with_context(state_get, self._tool_ctx))
        self.registry.register(with_context(state_set, self._tool_ctx))
        self.registry.register(with_context(state_diff, self._tool_ctx))
        self.registry.register(with_context(budget_status, self._tool_ctx))
        # 程序组合（隔离子线程、防递归，同门控）
        self.registry.register(with_context(program_call, self._tool_ctx), read_only=False)

    # —— LLM 路由：LLMRouter 建立 + 适配器注册（原 __init__ 第 4 段）——
    def _init_router(self, *, model: Optional[str], api_key: Optional[str],
                     base_url: str, llm_adapter: Optional[BaseLLMAdapter]) -> None:
        self.router = LLMRouter(default_model=model)
        # 未显式指定模型时，注入的适配器挂到合成键上：
        # ① LLMRouter.adapter_for 明确拒绝 None 键（llm.py），注册到 None 永远取不到；
        # ② 合成键不会与 models.json 里的真实模型同名，因此不会被 build_router_from_env
        #    的配置注册覆盖（否则测试注入的 mock 会被真适配器顶掉、发出真实 API 调用）。
        _key = model or "__injected__"
        # 可注入 mock adapter（测试/离线）；默认 DeepSeek 真实接入
        if llm_adapter is not None:
            self.router.register(_key, llm_adapter, make_default=True)
            self.model = _key
            return
        elif model:
            self.router.register(
                model,
                DeepSeekAdapter(
                    api_key=api_key or self._env.get("DEEPSEEK_API_KEY", ""),
                    model=model,
                    base_url=base_url,
                ),
            )
            # 多模型自动注册：env 中存在对应 key 即接入（解除"仅 DeepSeek"印象）
        from app.llm_registry import build_router_from_env

        build_router_from_env(self.router, self._env, self.model)

    # —— 每轮运行上下文 ContextVar（多会话并发隔离）——
    def _init_contextvars(self) -> None:
        # 每轮模型覆盖（/api/chat 的 model 字段可切换供应商）。
        # 用 ContextVar（非实例变量）：多会话并发请求互不覆盖（ContextVar 随 asyncio task 传播）
        self._run_model_ctx: ContextVar = ContextVar("run_model", default=None)
        self._stream_cb_ctx: ContextVar = ContextVar("stream_cb", default=None)
        # 实时思考通道（2026-09-06）：reasoning_content delta 独立于 content 上抛，
        # 与 _stream_cb_ctx 成对 set/clear，语义见 graph_runtime.llm_node。
        self._reasoning_cb_ctx: ContextVar = ContextVar("reasoning_cb", default=None)
        self._thread_id_ctx: ContextVar = ContextVar("thread_id", default="")

    # —— MCP adapter 运行态字典（重连/失败治理）——
    def _init_adapter_state(self) -> None:
        self._adapters: List[MCPToolAdapter] = []
        self._adapter_by_source: Dict[str, MCPToolAdapter] = {}  # source name -> adapter (for reconnect)
        self._adapter_last_failure: Dict[str, float] = {}  # source -> last failure timestamp (for reconnect delay)
        # 启动即失败（尚未注册任何工具）的 adapter：不丢弃，留在重试候选里，
        # 由 _try_reconnect_dead_adapters 在下一轮 run 按同样 30s 节流重试（2026-09-11）
        self._adapter_start_failed: Dict[str, MCPToolAdapter] = {}
        # 正在重连的 source 集合：多会话并发 run 时防止同一 adapter 被重复 initialize
        self._adapter_reconnecting: set = set()

    # —— 并发锁（start 防抖 / 线程串行化 / 程序编译互斥）——
    def _init_locks(self) -> None:
        self._start_lock = asyncio.Lock()  # start() 并发防抖（多线程 HTTP server 下防重复注册）
        # 会话级并发锁：同一 thread_id 的 run/resume 串行化（多线程 HTTP server 下并发请求竞态防护）
        self._thread_locks: Dict[str, asyncio.Lock] = {}
        # 线程级工具组覆盖：协作多智能体按角色收窄工具面（None=全量，set()=仅本地工具）
        self._thread_tool_groups: Dict[str, Optional[set]] = {}
        # 线程级跳过 planner：协作 agent 角色明确无需预规划
        self._thread_no_plan: set = set()
        # 程序物化/运行锁（实例级）：_exec_program 构建局部图（不改写实例级
        # graph_spec / self.app，2026-09-11 并发修复），但 to_graph_spec +
        # build_graph + _programs[pid] 注册表更新仍需串行化——同 pid 并发重编译
        # 会互相覆盖注册表。默认 loop 不触碰这些状态，不受本锁影响。
        # 锁序：thread_lock → program_lock。_exec_program 内部只调用 lock-free 的
        # _run_impl，不会反向获取 thread_lock，故不存在重入死锁。
        self._program_lock = asyncio.Lock()

    # —— 图实例与程序挂起续跑登记 ——
    def _init_graph_state(self) -> None:
        self.app: Optional[SynapseGraph] = None
        # 程序局部图挂起登记（2026-09-11 并发修复）：程序 run 用局部图
        # （build_graph(assign_global=False)），若中途 HITL 挂起，resume 必须在
        # **同一张图**上续跑——用 self.app 默认图续跑会把程序拓扑换成默认拓扑。
        # 仅挂起时登记、续跑后（非挂起）清除；进程级（重启丢失，与 checkpoint
        # 恢复后重走 _exec_program 的路径一致，不额外持久化）。
        self._thread_apps: Dict[str, Any] = {}

    # —— 会话持久化 saver / sessions 表 / 回滚历史 ——
    def _init_saver(self, *, checkpoint_path: Optional[str]) -> None:
        # 会话持久化：SQLite saver（长程任务/重启恢复）；默认项目根 synapse_checkpoints.db，
        # 可传 checkpoint_path 隔离（测试用 tmp 防跨测试串台）
        self.saver = SQLiteCheckpointSaver(str(checkpoint_path or _DEFAULT_CHECKPOINT_DB))
        self._step_saver = MemoryCheckpointSaver()  # 图内每步快照（内存，快）
        self.sessions: Dict[str, SynapseState] = {}
        # 状态回滚历史（2026-09-04）：每节点结束由图 on_node_end 钩子深拷贝存档到此，
        # 供「用户反悔」类场景回退到上一节点。进程级（重启丢失），与 SQLite 持久 checkpoint 互补。
        self._rollback_history: Dict[str, List[dict]] = {}

    # —— 后台任务治理（信号量限流 / 超时 / 失败计数）——
    def _init_background_tasks(self) -> None:
        self._bg_tasks: set = set()  # 后台任务引用（轨迹经验提炼等，防 GC）
        self._session_saves: Dict[str, set] = {}
        # 后台任务治理（2026-09-02 审计修复）：无上限/无超时/无失败记录会导致
        # 大量结束请求瞬间堆积后台 task
        self._bg_sem: Optional[asyncio.Semaphore] = None   # 惰性创建（须在事件循环内）
        self._bg_max = int(get_config().server.max_bg_tasks)  # 后台任务并发上限
        self._bg_timeout = float(get_config().server.bg_timeout)  # 单个后台任务超时（秒）
        self._bg_skipped = 0     # 因并发满被跳过的后台任务计数（可观测）
        self._bg_failures = 0    # 后台任务失败计数（不再静默丢弃）

    # —— 可观测性：tracer / ledger / CoT / 传输层故障计数 / 启动标志 ——
    def _init_observability(self, *, echo: bool) -> None:
        self.tracer = GraphTracer(echo=echo)
        self.ledger = GraphLedger()  # 成本账本（编译范式摊销曲线分母）
        self._cot = CoTProcessor()
        self._group_failures: Dict[str, Dict[str, int]] = {}  # 传输层故障计数：per-thread 隔离（thread_id → {group: count}）
        self._global_group_failures: Dict[str, int] = {}  # 传输层故障计数：全局维度（group → count）——MCP server 是共享资源，任一线程累计即可下线交叠空转
        self._started = False


