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

# 终回复代码块采集（产物 type=code）：提取 ```lang ... ``` 围栏，去噪 + 去重
_CODE_BLOCK_RE = re.compile(r"```(\w*)\n(.*?)```", re.S)


def _reg_code_artifacts(thread_id: str, text: str) -> None:
    """从最终回复提取代码围栏登记为产物。

    B（收紧）：仅收**带语言标签**且 **≥5 行**的围栏——无标签的示意图/伪代码
    （如 '第 1 轮: [Sys] → 算 KV' 这类讲解用 ASCII 图）不再当产物。
    A（落盘）：snippet 同步写入 artifacts/code/ 实体文件，可下载（不再 DB-only）。
    app 类型：```app 代码块登记为「应用」产物，meta 保存完整 HTML 供前端 iframe 渲染。
    """
    seen = set()
    seq = 0
    for m in _CODE_BLOCK_RE.finditer(text or ""):
        lang = (m.group(1) or "").strip().lower()
        code = m.group(2).strip()
        if not lang or lang in ("text", "plain", "txt"):
            continue  # 无语言标签 = 示意图/伪代码，不收
        if code.count("\n") + 1 < 5:
            continue  # 少于 5 行不收
        key = (lang, code[:120])
        if key in seen:
            continue
        seen.add(key)
        seq += 1
        first = code.splitlines()[0].strip()[:48] if code.splitlines() else lang
        if lang == "app":
            # HTML 应用：提取标题，完整 HTML 存 meta，供前端 AppRenderer 直接渲染
            title_m = re.search(r"<title[^>]*>([^<]+)</title>", code, re.I)
            app_title = title_m.group(1).strip() if title_m else (first or "可交互应用")
            artifacts.add(
                thread_id=thread_id, type="app",
                name=app_title, uri="", source="reply",
                meta={"html": code, "title": app_title},
            )
        else:
            rel = artifacts.stage_code_text(code, thread_id, lang, first, seq)
            artifacts.add(
                thread_id=thread_id, type="code",
                name=first or lang, uri=rel or "", source="reply",
                meta={"lang": lang, "snippet": code[:3000]},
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

# 强制人工审批：跨实例 A2A 委派属于对外操作（可能涉及其它实例的执行 / 成本 / 数据），
# 无论全局 HITL 模式（default/full/strict）如何，一律先挂起等人确认，不被 full 模式绕过。
FORCE_APPROVE = {"a2a_delegate"}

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
def _prompts_version() -> str:
    """当前提示词包版本（惰性导入防循环依赖）。"""
    try:
        from app.prompts import PROMPTS_VERSION
        return PROMPTS_VERSION
    except Exception:  # noqa: BLE001
        return "unknown"


class ToolAgent(ProgramMixin, SessionMixin, ToolsMixin, GuardMixin, MemoryMixin):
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
        max_tool_result_chars: int = 16000,
        max_context_tokens: int = 24000,
        max_steps: int = 40,
        max_empty_yields: int = 3,  # 连续"无产出"工具调用上限（含超时/空返回）→ 强制收尾
        enable_planning: bool = True,
        scene_hint: Optional[str] = None,  # 场景提示（人脑系统1/2）："dialogue"=跳过规划 / "task"=强制规划 / None=LLM 自适应判断
        enable_verification: bool = True,
        max_verifications: int = 2,
        echo: bool = True,
        llm_adapter: Optional[BaseLLMAdapter] = None,
        memory_path: Optional[str] = None,
        memory: Optional[BaseMemoryStore] = None,  # 依赖倒置：只依赖核心库记忆抽象，具体实现可注入
        checkpoint_path: Optional[str] = None,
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
        self.max_verifications = max_verifications  # U2: 单工具验证失败重试上限（防验证死循环）
        # —— Agent 即编译器：路由前置（默认关，零行为变化）——
        # 关：所有请求走既有 loop。开：结构化请求（命中已注册程序）走编译路径，闲聊仍走 loop。
        # 运行时经 set_program_routing() 切换；默认由 SA_PROGRAM_ROUTING=1 开启。
        self.enable_program_routing = get_config().program.program_routing
        # —— 对话主链自动生产（Agent 即编译器·产线接通）——
        # 语义：enable_program_routing=True（路由未命中）且疑似可程序化任务时，现场
        # produce_and_run 编译→影子线程验证→注册进池→主线程正式跑，实现"程序自生产"。
        # 默认跟随路由开关（开路由即自产）；SA_AUTO_COMPILE=0 可单独强关（紧急闸）。
        # 判定闸 _looks_programmable 宁缺毋滥 + 每会话 _ac_max_per_thread 限次防失控。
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
        # 长期记忆（记忆即决策）：Agent 主动 remember() 写入，检索注入，反馈分驱动遗忘
        self._memory = memory if memory is not None else MemoryStore(memory_path)
        # 语义检索装配（M5 混合检索）：fastembed 进程内优先 / Ollama 兜底，不可用自动旁路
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
        # 超级进化记忆 · 第 1 层：原文存档（transcripts.db，FTS5 全文检索，独立 DB 可单独清理）
        # SA_TRANSCRIPTS_DB（体验副本/隔离实例用）优先——否则副本会共用主实例的原文存档
        _tr_env = os.environ.get("SA_TRANSCRIPTS_DB")
        if _tr_env:
            _tr_path: Optional[str] = _tr_env
        elif memory_path:
            _tr_path = os.path.join(os.path.dirname(str(memory_path)) or ".", "transcripts.db")
        else:
            _tr_path = None  # 交给 TranscriptStore 走 config.storage.transcripts_db
        self._transcripts = TranscriptStore(_tr_path)

        self.registry = ToolRegistry(name="agent")
        # SA_DISABLE_TOOLS=逗号分隔工具名：注册期直接过滤（体验副本/受限实例用，
        # 禁用工具不进 schema 模型不可见——比调用点拦截更彻底）
        _disabled = set(get_config().tools.disable_tools)
        if _disabled:
            self.registry.disabled = _disabled
            print(f"[agent] 已禁用工具: {sorted(_disabled)}", flush=True)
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
            """显式检索长期记忆/情景（区别于自动注入）。query 关键词；k 条数。

            source: trusted（仅 user，默认）/ tool（外部提炼，带警示）/ scene（会话情景快照）/ all。
            trusted=默认只回用户明示记忆；agent 推断类记忆用 source=all 检索后自行判断可信度。
            """
            if source == "scene":
                scenes = self._memory.list_scenes(limit=max(k, 5))
                hits = [sc for sc in scenes
                        if query.lower() in sc["digest"].lower()] if query else scenes
                if not hits:
                    return f"未找到相关情景（source={source}）"
                return "\n".join(
                    f"- [情景/{sc['thread_id'][-8:]}] {sc['digest']}" for sc in hits[:k])
            if source == "tool":
                src_filter = ("tool",)
            elif source == "all":
                src_filter = None
            else:
                src_filter = TRUSTED_SOURCES
            mems = self._memory.search(query, k=k, sources=src_filter)
            if not mems:
                return f"未找到相关记忆（source={source}）"
            lines = []
            for m in mems:
                label = {"user": "用户", "agent": "Agent 推断",
                         "tool": "[外部来源·未经人工确认]"}.get(m["source"], m["source"])
                # 行首带 [#id]：供 memory_link/memory_related 引用（记忆图谱建边入口）
                lines.append(f"- [#{m.get('id')}] [{m['kind']}/{label}] {m['content']}")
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
        self.registry.register(with_context(program_call, self._tool_ctx))

        self.router = LLMRouter(default_model=model)
        # 未显式指定模型时，注入的适配器挂到合成键上：
        # ① LLMRouter.adapter_for 明确拒绝 None 键（llm.py），注册到 None 永远取不到；
        # ② 合成键不会与 models.json 里的真实模型同名，因此不会被 build_router_from_env
        #    的配置注册覆盖（否则测试注入的 mock 会被真适配器顶掉、发出真实 API 调用）。
        _key = model or "__injected__"
        # 可注入 mock adapter（测试/离线）；默认 DeepSeek 真实接入
        if llm_adapter is not None:
            self.router.register(_key, llm_adapter, make_default=True)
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
        # 每轮模型覆盖（/api/chat 的 model 字段可切换供应商）。
        # 用 ContextVar（非实例变量）：多会话并发请求互不覆盖（ContextVar 随 asyncio task 传播）
        self._run_model_ctx: ContextVar = ContextVar("run_model", default=None)
        self._stream_cb_ctx: ContextVar = ContextVar("stream_cb", default=None)
        # 实时思考通道（2026-09-06）：reasoning_content delta 独立于 content 上抛，
        # 与 _stream_cb_ctx 成对 set/clear，语义见 graph_runtime.llm_node。
        self._reasoning_cb_ctx: ContextVar = ContextVar("reasoning_cb", default=None)
        self._thread_id_ctx: ContextVar = ContextVar("thread_id", default="")
        self._adapters: List[MCPToolAdapter] = []
        self._adapter_by_source: Dict[str, MCPToolAdapter] = {}  # source name -> adapter (for reconnect)
        self._adapter_last_failure: Dict[str, float] = {}  # source -> last failure timestamp (for reconnect delay)
        # 启动即失败（尚未注册任何工具）的 adapter：不丢弃，留在重试候选里，
        # 由 _try_reconnect_dead_adapters 在下一轮 run 按同样 30s 节流重试（2026-09-11）
        self._adapter_start_failed: Dict[str, MCPToolAdapter] = {}
        # 正在重连的 source 集合：多会话并发 run 时防止同一 adapter 被重复 initialize
        self._adapter_reconnecting: set = set()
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
        self.app: Optional[SynapseGraph] = None
        # 程序局部图挂起登记（2026-09-11 并发修复）：程序 run 用局部图
        # （build_graph(assign_global=False)），若中途 HITL 挂起，resume 必须在
        # **同一张图**上续跑——用 self.app 默认图续跑会把程序拓扑换成默认拓扑。
        # 仅挂起时登记、续跑后（非挂起）清除；进程级（重启丢失，与 checkpoint
        # 恢复后重走 _exec_program 的路径一致，不额外持久化）。
        self._thread_apps: Dict[str, Any] = {}
        # 会话持久化：SQLite saver（长程任务/重启恢复）；默认项目根 synapse_checkpoints.db，
        # 可传 checkpoint_path 隔离（测试用 tmp 防跨测试串台）
        self.saver = SQLiteCheckpointSaver(str(checkpoint_path or _DEFAULT_CHECKPOINT_DB))
        self._step_saver = MemoryCheckpointSaver()  # 图内每步快照（内存，快）
        self.sessions: Dict[str, SynapseState] = {}
        # 状态回滚历史（2026-09-04）：每节点结束由图 on_node_end 钩子深拷贝存档到此，
        # 供「用户反悔」类场景回退到上一节点。进程级（重启丢失），与 SQLite 持久 checkpoint 互补。
        self._rollback_history: Dict[str, List[dict]] = {}
        self._bg_tasks: set = set()  # 后台任务引用（轨迹经验提炼等，防 GC）
        # 后台任务治理（2026-09-02 审计修复）：无上限/无超时/无失败记录会导致
        # 大量结束请求瞬间堆积后台 task
        self._bg_sem: Optional[asyncio.Semaphore] = None   # 惰性创建（须在事件循环内）
        self._bg_max = int(get_config().server.max_bg_tasks)  # 后台任务并发上限
        self._bg_timeout = float(get_config().server.bg_timeout)  # 单个后台任务超时（秒）
        self._bg_skipped = 0     # 因并发满被跳过的后台任务计数（可观测）
        self._bg_failures = 0    # 后台任务失败计数（不再静默丢弃）
        self.tracer = GraphTracer(echo=echo)
        self.ledger = GraphLedger()  # 成本账本（编译范式摊销曲线分母）
        self._cot = CoTProcessor()
        self._group_failures: Dict[str, Dict[str, int]] = {}  # 传输层故障计数：per-thread 隔离（thread_id → {group: count}）
        self._global_group_failures: Dict[str, int] = {}  # 传输层故障计数：全局维度（group → count）——MCP server 是共享资源，任一线程累计即可下线交叠空转
        self._started = False

    # ---------- 生命周期 ----------

    async def start(self, which: str = "all") -> List[str]:
        """启动并初始化 MCP Servers、注册工具、组装图。返回注册的工具名。

        逐 server 容错：单个 MCP Server 启动失败（凭据/网络/目录问题）自动跳过，
        不影响其余 server 与整体引擎可用性。启动锁防并发重复初始化（ThreadingHTTPServer
        多线程下多个请求同时触发 ensure_agent 会导致工具重复注册）。
        """
        if self._started:
            return [s.name for s in self.registry.list_tools()]
        async with self._start_lock:
            if self._started:
                return [s.name for s in self.registry.list_tools()]
            self._adapters = build_adapters(self._env, which)
            ok: List[MCPToolAdapter] = []
            self._adapter_start_failed = {}
            for adapter in self._adapters:
                # stdio server 偶发启动慢（子进程 spawn / Node 冷启动），重试一次
                max_attempts = 1 if adapter._url else 2
                last_exc = None
                for attempt in range(max_attempts):
                    try:
                        await adapter.initialize()
                        adapter.register_to_synapse(self.registry)
                        self._apply_adapter_sensitive(adapter)
                        ok.append(adapter)
                        last_exc = None
                        break
                    except Exception as exc:  # noqa: BLE001 - 单 server 失败跳过
                        logger.warning("[mcp] server 启动失败跳过: %s", exc)
                        last_exc = exc
                        if attempt < max_attempts - 1:
                            print(f"[agent] server '{adapter.name}' 第{attempt+1}次启动失败，2s后重试: {type(exc).__name__}: {str(exc)[:80]}")
                            await asyncio.sleep(2)
                if last_exc:
                    print(f"[agent] server '{adapter.name}' 启动失败，跳过（运行期将自动重连）: {type(last_exc).__name__}: {str(last_exc)[:120]}")
                    # 不丢弃：登记为启动失败候选，下一轮 run 起按 30s 节流自动重连，
                    # 免去"单个 server 启动慢就必须重启后端"（2026-09-11 Bug1）
                    self._adapter_start_failed[adapter.name] = adapter
                    self._adapter_last_failure[adapter.name] = time.time()
            self._adapters = ok
            # Build source -> adapter mapping for runtime reconnect
            self._adapter_by_source = {a.name: a for a in ok}
            if not ok:
                raise SynapseError("所有 MCP Server 均启动失败，Agent 引擎不可用")
            build_graph(self)
            self._started = True
            return [s.name for s in self.registry.list_tools()]

    def _build_graph(self) -> None:
        """向后兼容别名：原 _build_graph 已外置为 app.graph_runtime.build_graph。

        保留以兼容测试与脚本中 ``agent._build_graph()`` 的调用（行为等价）。
        """
        return build_graph(self)

    # ---- session_io 外置方法的向后兼容别名（任务 152 把 7 个会话/历史 IO 方法移到 app.session_io）----

    async def close(self) -> None:
        for adapter in reversed(self._adapters):
            await adapter.close()
        # 启动失败/重连中失败的候选也兜底关闭（adapter.close 幂等；
        # initialize 失败时内部已关一次，此处防重连尝试后遗留句柄）
        for adapter in self._adapter_start_failed.values():
            await adapter.close()
        self._adapter_by_source.clear()
        self._adapter_start_failed.clear()
        self._adapter_reconnecting.clear()
        self._started = False

    async def __aenter__(self) -> "ToolAgent":
        await self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def run(
        self,
        thread_id: str,
        user_message: str,
        *,
        stream: bool = False,
        on_token: Optional[Callable[[str], None]] = None,
        on_reasoning: Optional[Callable[[str], None]] = None,
        model: Optional[str] = None,
        mode: str = "code",
    ) -> Dict[str, Any]:
        """处理一轮用户消息。返回 {reply} / {pending} / {error}。

        会话级并发锁：同一 thread_id 的并发请求排队执行（防 state 竞态/实例变量互踩）。
        """
        async with self._lock_for(thread_id):
            return await self._run_impl(
                thread_id, user_message, stream=stream,
                on_token=on_token, on_reasoning=on_reasoning, model=model,
                mode=mode,
            )

    async def _run_impl(
        self,
        thread_id: str,
        user_message: str,
        *,
        stream: bool = False,
        on_token: Optional[Callable[[str], None]] = None,
        on_reasoning: Optional[Callable[[str], None]] = None,
        model: Optional[str] = None,
        mode: str = "code",
        app: Optional["SynapseGraph"] = None,
        program: Optional[Dict[str, Any]] = None,
        baseline_pid: Optional[str] = None,
    ) -> Dict[str, Any]:
        """处理一轮用户消息。返回 {reply} / {pending} / {error}。

        ``stream=True`` 时 LLM 增量经 ``on_token``（content，同步回调，工作线程执行）
        与 ``on_reasoning``（思考通道）实时上抛——只上抛最终回答轮的文本增量，
        工具调用轮不流式。空串语义：content 通道 = 轮次重置、reasoning 通道 = 思考段重置。

        并发隔离（2026-09-11）：程序运行上下文经参数传入，不再读写实例级
        ``self.app`` / ``self.graph_spec`` / ``self._in_program_run`` / ``self._program_run``
        / ``self._baseline_pid``——否则并发默认 loop 会读到程序 run 的拓扑与预算，
        被错误注入 ``_program_id``/预算护栏（跨会话污染）。
        - ``app``：本轮使用的图（程序 run 传局部图；缺省用 ``self.app`` 默认图）。
        - ``program``：``{program_id, budget}``，非空即程序 run → 抑制路由前置 +
          注入预算/身份。
        - ``baseline_pid``：摊销基线 run（默认 loop 但不得再路由进程序），打
          ``loop:<pid>`` 账本标签。
        """
        _app = app if app is not None else self.app
        if _app is None:
            return {"error": "引擎未初始化（start() 未调用）"}
        state = self.sessions.get(thread_id)
        if state is None:
            # 从持久化恢复（长程任务：重启后消息历史/挂起态仍在）
            state = await session_io.restore_session(self, thread_id)
        elif sp.get(state, INTERRUPT_KEY):
            if self._approval_timed_out(state):
                # 审批挂起超时（2026-09-11 Bug3）：自动拒绝作废，按新消息继续跑，
                # 不再把会话永久卡在"请先审批"。下方 sanitize 会清掉未配对的
                # assistant(tool_calls)。
                _ttl = int(float(get_config().hitl.approval_timeout_s or 0))
                self._clear_pending_approval(state)
                state.max_steps = self.max_steps
                state.messages.append({
                    "role": "system",
                    "content": (f"⚠ 上一条工具审批等待超过 {_ttl}s 未响应，"
                                "已自动拒绝作废；以下按新的请求继续执行。"),
                })
                self._thread_apps.pop(thread_id, None)
                session_io.persist_session(self, thread_id, state)
            else:
                return {"error": f"thread '{thread_id}' 处于挂起状态，请先审批（/api/resume）"}
        else:
            state.max_steps = self.max_steps  # 运行时同步最新步数上限（set_max_steps 即时生效）
        # 中断/取消后可能残留未配对 assistant(tool_calls)，下次喂给 LLM 会 400；
        # 无论窗口是否裁剪都先做一轮尾部清理。
        session_io.sanitize_messages(state)
        dropped = session_io.trim_history(state)
        self._stream_cb_ctx.set(on_token if stream else None)
        self._reasoning_cb_ctx.set(on_reasoning if stream else None)
        self._run_model_ctx.set(model or self.model)
        self._thread_id_ctx.set(thread_id)
        from app.file_snapshot import set_thread_id as _set_snap_thread
        _set_snap_thread(thread_id)
        # 会话级依赖注入：session_info 等 ctx 工具经 ContextVar 读本线程状态
        # （ctx.model 曾在此被赋值共享 ToolContext——并发会话交叉覆盖 + 无消费方
        # （session_info 已直接读 _run_model_ctx），已删除，竞态根除）
        # 步数熔断按「单轮任务」计：清零历史累计，避免 thread 用久后 step_count
        # 跨轮/跨重启累积到 max_steps 导致该会话永久熔断（multi-day 持久化引入的回归）。
        # 挂起续跑（resume）不改 step_count，同一任务的续跑仍受总步数约束防死循环。
        state.step_count = 0
        # 上一轮节点失败（state.error）不跨轮：新用户消息 = 新运行。此前不清会让
        # 出错线程的下一次提问带着旧错误直接瞬杀（2026-09-06 diag-crypto-p3 实测，
        # llm_node 400 后 error 残留在 checkpoint，续问必复现同错误）。
        state.error = None
        # MCP dead-group auto-recovery: attempt reconnect before building tools
        await self._try_reconnect_dead_adapters()
        # U1/U3: 新一轮重置重规划预算与连续失败计数（防跨轮累计锁死）
        sp.set(state, "_replan_count", 0)
        # _compress_count 不在此重置：跨轮续跑（步数超限/继续）时保留累积，
        # 达到阈值触发 context_reset；任务正常完成时由 final_node 清零。
        sp.set(state, "_tool_fail_streak", 0)
        # U2: 重置验证门计数与残留标志
        sp.set(state, "_verify_attempts", 0)
        sp.pop(state, "_verify_issue", None)
        sp.pop(state, "verify_warnings", None)
        # 清理上轮产物字段，避免跨轮/跨窗口污染（如 generated_images 被持久化后，
        # 新窗口继续同一 thread 时把旧图再次当成本轮产物返回）。
        # 注意：_tool_seq 必须逐轮清理——不清理会让异常序列检测
        # 把历史轮调用算进"最近4次/累计8次"造成跨轮误报误锁。
        # 同批跨轮泄漏（第二批）：_refusal_checked/_hallucination_checked 是
        # first-turn-only 纠正开关；
        # total_tokens/input_tokens/cache_* 是"本轮"指标，跨轮累积即口径错误；
        # used_memories 残留会让上轮记忆在本轮重复收 feedback。
        for _turn_key in (
            "generated_images", "tools_used", "tool_calls_log", "thinking_logs",
            "skills_used", "_engine_warns",
            "_truncated", "_empty_yield_streak",
            # 注：无工具档位键需清理——lite/full 状态机已整体移除（2026-09-06 路径乙：
            # schema 出口瘦身替代降档，恒注入全量，tools_md5 单一恒定，前缀天然稳定）。
            "_a2a_delegations", "_tool_tokens", "_quality_nudges", "_refusal_addressed",
            "_tool_seq",
            "total_tokens", "input_tokens",
            "cache_read_tokens", "cache_creation_tokens", "used_memories",
            "_hallucination_checked",
            "_unverified_answer", "plan_incomplete",
            "_tool_cache_hits", "_explore_reads",
            "_budget_hit",
            # 程序身份是**每轮瞬态**，由本函数下方按运行态重新注入
            # （program 参数 → program_id；baseline_pid → loop:pid）。若上一轮是
            # 程序运行、本轮是普通 loop 且 state 仍在内存（未走 restore 的剥离路径），
            # 残留的 _program_id 会让 ledger 把普通 loop 误归因到该程序名下。
            "_program_id",
            # 2026-09-06：last_usage/_last_model/last_tool_call 是**上轮/上次进程**
            # 的 LLM 账本残留。跨 run 不清 → 重启后 checkpoint 恢复的旧 usage 被
            # 首个不发 LLM 的节点（如多轮短路 planner）的 node_end 读到并 emit 到
            # trace/ledger → 幻影用量（实测 planner 事件带重启前 91198/77248）。
            # 新 run 的 LLM 调用（llm_node/planner 真调分支）会重新写这些键；
            # verify 门只读 tool_node 本轮刚写的 last_tool_call，不受影响。
            # resume（_resume_impl → app.resume）不经过本清理区，挂起续跑状态保留。
            LAST_USAGE_KEY, LAST_MODEL_KEY, LAST_TOOL_CALL_KEY,
            # 2026-09-06 审查新增：循环/重复检测的 thread 级残留键。_recent_tool_sigs
            # （[dup] 3 连窗口）/_dup_sig（同签名只提示一次的去重标记）跨 run 不清 →
            # 新任务首几条调用会拿上轮残留签名误判"连打"（误注入改道提示）；它们与
            # _tool_seq/tool_calls_log 同为"本轮检测输入"，应每 run 从零累计。
            "_recent_tool_sigs", "_dup_sig",
            # 审批瞬态键（2026-09-11 Bug2）：均为"单次挂起/单批并行调用"语义，
            # 新用户消息 = 新运行，绝不跨轮继承。reject 路径 route_approval 已清
            # 一次；此处兜底覆盖 reject 后异常退出 / 步数超限中断 / 旧 checkpoint
            # 残留等路径——否则 _deferred_calls 里的剩余调用会在后续轮次被
            # tool_node 取出静默执行（等于绕过审批）。resume 走 _resume_impl，
            # 不经过本清理区，挂起续跑不受影响。
            TOOL_CALL_KEY, KEY_DEFERRED_CALLS,
            "_chat_only", "_chat_only_hinted",
            KEY_PENDING_APPROVAL_NODE, KEY_PROGRAM_CALL_PENDING,
        ):
            sp.pop(state, _turn_key, None)
        # 动态前缀清理：_sem_hits_<tool> 是语义锁累计计数（键名含工具名无法在显式
        # 清单列全）。跨 run 不清 → 上轮任务计数残留会把新任务推到锁阈值（例：任务 A
        # 累计 4 次未锁，任务 B 同 thread 再调该工具 1 次即 tot=5 误锁）。与 _tool_seq
        # 同为检测输入，每 run 归零。列表推导复制键集避免遍历中改 dict。
        for _sk in [k for k in state.scratchpad if k.startswith("_sem_hits_")]:
            sp.pop(state, _sk, None)
        # Agent 即编译器：把本次运行的「程序身份」打进 scratchpad，供 ledger 按
        # program_id 归因（SynapseState 无 meta 字段，主路径靠 scratchpad）。
        # baseline 运行（默认 loop 跑同任务）打 "loop:<pid>" 标签，作摊销真分母。
        # 2026-09-11 并发修复：身份经参数传入，不读实例级 _program_run/_baseline_pid
        # （否则并发默认 loop 会被误归因到别会话正在跑的程序）。
        if program:
            sp.set(state, "_program_id", program["program_id"])
        elif baseline_pid:
            sp.set(state, "_program_id", "loop:" + baseline_pid)
        try:
            # 历史摘要压缩：裁剪掉早期对话时，用一次 LLM 调用把要点提炼成摘要，
            # 后续轮注入——省 token 同时不丢早期信息（目标/路径/结论/未完成项）
            if dropped:
                try:
                    await session_io.compress_history(self, state, dropped)
                except Exception as exc:  # noqa: BLE001 - 压缩失败不影响主流程
                    logger.warning("[engine] 历史摘要压缩失败: %s", exc)
                    logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
            # 路由前置（Agent 即编译器）：仅开启 + 未在程序/baseline 运行中（防递归）
            # + 命中已注册程序时，接管流量走编译路径；否则维持默认 loop。默认关闭 → 零行为变化。
            # scene_hint=dialogue 整段豁免（自动路由 + 自动编译）：闲聊场景零程序化——
            # keywords（"报告"/"数据库"）与判定闸词表在对话里都是高频误触源；
            # 显式 @program 直呼在消息解析层、不受此影响。
            # 2026-09-11 并发修复：程序/baseline 身份经参数判定，不读实例级标志
            # （并发默认 loop 会误读到别会话的 True 而漏路由）。
            if (self.enable_program_routing and not program and not baseline_pid
                    and self.scene_hint != "dialogue"):
                _pid = self._route_program(user_message)
                if _pid:
                    return await self._exec_program(_pid, thread_id, user_message, model=model)
                # —— 产线接通：路由未命中 → 疑似可程序化新任务 → 现场编译现产现用 ——
                # 判定闸（_looks_programmable）宁缺毋滥；编译/验证全程在影子线程完成，
                # 未通过一律返回 None 无缝降级 loop，绝不阻断对话。
                _auto = await self._maybe_auto_compile(user_message, thread_id, model=model)
                if _auto is not None:
                    return _auto
            # 孤儿 user 收尾：上轮中断遗留的"无 assistant 回复 user"与新消息隔离，
            # 防模型把旧请求当本轮待办一起处理（2026-09-06 C盘+加密货币实测）。
            session_io.seal_orphan_user(state)
            state.messages.append({"role": "user", "content": user_message})
            # 用户指令/偏好确定性捕获（引擎级，不依赖模型自觉调 remember）：
            # 带行为范围的指令（以后/你应该/回答必须…）与显式偏好（我喜欢/我习惯）
            # 直接 source=user 入库，原话即 evidence；当轮请求（"你可以帮我查下"）不触发。
            # 协作 agent 线程（collab- 前缀）跳过：角色设定不是用户偏好，避免污染全局记忆。
            if not thread_id.startswith("collab-"):
                try:
                    from app.memory_store import capture_user_directive
                    _cap = capture_user_directive(user_message)
                    if _cap:
                        self._memory.add("preference", _cap, importance=4,
                                         source="user", evidence=_cap)
                        print(f"[memory:{thread_id[-8:]}] 捕获用户指令/偏好（source=user）：{_cap[:60]}", flush=True)
                except Exception as exc:  # noqa: BLE001 - 捕获失败不影响主流程
                    logger.warning("[engine] 产物捕获失败: %s", exc)
                    logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
            # 程序运行期预算注入（仅程序 run 经 ``program`` 参数传入时生效；默认 loop 为 None）。
            # max_steps 直接收紧 state.max_steps；max_tokens/deadline_s 经 _program_budget 交给
            # llm_node 包裹护栏（route_llm 见 _budget_hit 收尾）。
            _pr = program
            if _pr:
                _b = _pr["budget"]
                if _b.get("max_steps"):
                    state.max_steps = min(state.max_steps, int(_b["max_steps"]))
                if _b.get("max_tokens") or _b.get("deadline_s"):
                    sp.set(state, "_program_budget", {
                        "max_tokens": int(_b.get("max_tokens", 0) or 0),
                        "deadline_s": int(_b.get("deadline_s", 0) or 0),
                    })
                if _b.get("deadline_s"):
                    sp.set(state, "_program_deadline", time.monotonic() + int(_b["deadline_s"]))
            # 纯对话(Ask)模式：置线程级标记，llm_node 据此摘除全部工具 schema
            # （全引擎仅 llm_node 设置待执行 tool_calls，无 schema 即零工具/零文件副作用）
            if mode == "ask":
                sp.set(state, "_chat_only", True)
            _wall = float(os.environ.get("SA_RUN_WALL_LIMIT", "200"))
            if program and program.get("budget", {}).get("deadline_s"):
                _wall = min(_wall, float(program["budget"]["deadline_s"]))
            state.deadline_ts = time.monotonic() + _wall
            final = await _app.run(state)
            if app is not None and sp.get(final, INTERRUPT_KEY):
                # 程序局部图挂起：记下本图供 resume 续跑（见 _thread_apps）
                self._thread_apps[thread_id] = app
            elif app is not None:
                self._thread_apps.pop(thread_id, None)
            return self._finalize(thread_id, final)
        except asyncio.CancelledError:  # 用户点击"停止"：当前节点可能已生成 assistant(tool_calls 但还没执行 tool_node。
            # 若不清理，残留消息下次请求会触发 LLM 400。清理后落盘，再向上传播取消信号。
            session_io.sanitize_messages(state)
            sp.pop(state, TOOL_CALL_KEY, None)
            state.tool_calls = None
            sp.pop(state, NODE_DETAIL_KEY, None)
            session_io.persist_session(self, thread_id, state)
            raise
        except MaxStepsExceededError as _mse:
            _by_wall = getattr(_mse, "reason", "max_steps") == "wall_clock_deadline"
            _limit_txt = "本轮时间上限" if _by_wall else f"本轮最大执行步数（{self.max_steps}）"
            # 已达步数上限：尽量返回已有进展，避免向前端抛裸异常（SSE 会直接显示 error）
            last = ""
            for m in reversed(state.messages):
                if m.get("role") == "assistant" and m.get("content"):
                    last = m["content"]
                    break
            # ④ 长任务闭环：超限不再只是"重来一遍"——进度已存档（_autosave_long_task），
            # 指引用户用"继续"续跑（步数预算全新一轮，剩余步骤由 resume 块还原）。
            # 截断 = 本轮没跑完（即使计划已对账勾完，收尾汇总也多半没产出）→
            # 一律提示可续跑，进度已由 _autosave_long_task 存档。
            _pending = [s for s in (state.plan or [])
                        if isinstance(s, dict) and not s.get("done")]
            hint = (f"\n\n⚠ 已达{_limit_txt}，任务未完整结束。"
                    + (f"进度已存档：剩 {len(_pending)} 步未完成——回复「继续」即可带着"
                       "全新步数预算从断点接着跑（无需重头开始）。" if _pending else
                       "回复「继续」可从断点续跑（或设置面板调大「最大步数」后重跑）。"))
            state.final_output = (last + hint) if last else (
                f"⚠ 已达{_limit_txt}，任务未完成。"
                "回复「继续」可从断点续跑。")
            sp.set(state, "_truncated", True)  # 任务级失败信号：超限强制截断 = 任务未完成
            return self._finalize(thread_id, state)
        except Exception as exc:  # noqa: BLE001 - 兜底：任何未预期异常都必须 finalize，否则前端永远转圈
            # 清理残留的未配对 tool_calls，避免下次请求 LLM 400
            session_io.sanitize_messages(state)
            sp.pop(state, TOOL_CALL_KEY, None)
            state.tool_calls = None
            err_msg = f"{type(exc).__name__}: {exc}"
            print(f"[engine:{thread_id[-8:]}] 运行异常: {err_msg}", flush=True)
            # 上下文超限：提示用户清理会话或开启摘要压缩
            if "context" in err_msg.lower() and ("length" in err_msg.lower() or "exceed" in err_msg.lower() or "window" in err_msg.lower()):
                state.final_output = (
                    "⚠ 任务上下文超限，执行已中断。\n\n"
                    "建议：\n"
                    "1. 开启「历史摘要压缩」（设置面板 → 运行参数）\n"
                    "2. 或新建会话后重试\n"
                    "3. 长任务可分拆为多轮对话"
                )
            else:
                state.final_output = f"⚠ 执行出错：{err_msg[:200]}"
            sp.set(state, "_truncated", True)
            state.error = err_msg
            return self._finalize(thread_id, state)
        finally:
            self._stream_cb_ctx.set(None)
            self._reasoning_cb_ctx.set(None)
            self._run_model_ctx.set(None)
            self._thread_id_ctx.set("")  # 2026-09-02 审计修复：thread_id 此前漏清

    def _active_model(self) -> str:
        """当前轮次使用的模型名（/api/chat 传入覆盖，否则引擎实例默认）。

        回落链：本轮显式 model（_run_model_ctx）→ 引擎实例默认 model
        （构造时由 server.py 传入 configured_default_model()）。**不在取模型处加兜底/
        默认值**——model 必须在源头（ToolAgent 构造）设对，否则是构造点 bug，不该用
        `or` 掩盖。graph_runtime 的 llm_node/planner 直接调本方法，依赖 self.model
        已被正确初始化。
        """
        return self._run_model_ctx.get() or self.model

    def _spawn_bg(self, data: Any) -> "asyncio.Task":
        """治理后的后台任务派发（2026-09-02 审计修复）。

        原实现 `loop.create_task(coro)` 直接创建：无并发上限（大量结束请求瞬间堆积）、
        无超时的后台任务、失败静默丢弃（无法观测）。
        本方法用信号量限流 + 超时护栏 + 失败计数，让后台任务可控、可观测、不拖垮会话。

        `data` 兼容两种形态：可直接 await 的 coroutine/awaitable，或返回 awaitable 的
        可调用对象（coro 在任务内延迟求值，最外层在事件循环内完成，避免在同步方法
        `_finalize` 里构造协程带来的资源泄漏告警）。
        """
        async def _guarded() -> None:
            sem = await _acquire_or_skip()   # 并发满直接返回，不占槽
            if sem is None:
                return
            try:
                awaitable = data() if callable(data) else data
                # 用 asyncio.timeout 而非 wait_for：wait_for 会把 awaitable 再包一层
                # Task，凭空多占一次事件循环分片——快后台任务（如 ScriptedLLM 下无挂起的
                # 后台任务）会在 asyncio.run 拆解前被取消而落不了库。timeout 只
                # 监视而不新增 task 层，同一分片内即可跑完，同时保留超时护栏。
                async with asyncio.timeout(self._bg_timeout):
                    await awaitable
            except Exception as exc:  # noqa: BLE001 - 后台任务失败不影响主流程，只计数
                logger.warning("[engine] 后台任务失败: %s", exc)
                self._bg_failures += 1
            finally:
                sem.release()

        async def _acquire_or_skip():
            if self._bg_sem is None:
                self._bg_sem = asyncio.Semaphore(self._bg_max)
            if self._bg_sem.locked():
                # 并发已满：限时等待，超时则跳过并计数（治理的一部分）
                try:
                    await asyncio.wait_for(self._bg_sem.acquire(), timeout=self._bg_timeout)
                    return self._bg_sem
                except Exception:  # noqa: BLE001 - 并发满/超时获取不到 → 跳过
                    self._bg_skipped += 1
                    return None
            # 有可用并发额度：直接获取。此处刻意**不用 wait_for**——信号量未满时
            # `await acquire()` 全程无挂起，能让任务体在同一个 loop 分片内继续跑完
            # （否则多一重 wait_for 解析会把快后台任务推迟到 run 拆解后才执行）。
            await self._bg_sem.acquire()
            return self._bg_sem

        task = asyncio.get_running_loop().create_task(_guarded())
        self._bg_tasks.add(task)            # 持有强引用防 GC（原行为）
        task.add_done_callback(self._bg_tasks.discard)
        return task







    async def resume(self, thread_id: str, decision: str = "approve", note: Optional[str] = None, model: Optional[str] = None) -> Dict[str, Any]:
        """人类审批回执：approve / reject / 修正意见。会话级并发锁：与 run 串行化。"""
        async with self._lock_for(thread_id):
            return await self._resume_impl(
                thread_id, decision=decision, note=note, model=model,
            )

    async def _resume_impl(self, thread_id: str, decision: str = "approve", note: Optional[str] = None, model: Optional[str] = None) -> Dict[str, Any]:
        """人类审批回执：approve / reject / 修正意见。"""
        # 程序局部图挂起 → 必须在同一张图上续跑（2026-09-11 并发修复：程序 run
        # 不再改写 self.app，挂起的程序 run 用 self.app 续跑会换错拓扑）
        _app = self._thread_apps.get(thread_id) or self.app
        if _app is None:
            return {"error": "引擎未初始化"}
        state = self.sessions.get(thread_id)
        if state is None or "_interrupt" not in state.scratchpad:
            return {"error": f"thread '{thread_id}' 无挂起状态"}
        if self._approval_timed_out(state):
            # 迟到的审批回执（2026-09-11 Bug3）：挂起已超时作废，绝不能再放行
            # 工具执行——直接清理挂起态并返回错误。
            _ttl = int(float(get_config().hitl.approval_timeout_s or 0))
            _call = sp.get(state, INTERRUPT_KEY, {}).get("payload", {}).get("tool_call") or {}
            self._clear_pending_approval(state)
            self._thread_apps.pop(thread_id, None)
            session_io.persist_session(self, thread_id, state)
            return {"error": (f"审批已超时（>{_ttl}s 未响应），"
                              f"操作 '{_call.get('action') or _call.get('name') or '?'}' 已自动作废，"
                              "请重新发起")}
        self._run_model_ctx.set(model or self.model)
        self._thread_id_ctx.set(thread_id)
        from app.file_snapshot import set_thread_id as _set_snap_thread
        _set_snap_thread(thread_id)
        try:
            final = await _app.resume(state, decision=decision, note=note)
            if sp.get(final, INTERRUPT_KEY) is None:
                self._thread_apps.pop(thread_id, None)  # 挂起链结束
            return self._finalize(thread_id, final)
        finally:
            # ContextVar 全部复位（此前只复位 model——thread/stream 残留会
            # 泄漏到同一 task 的后续代码）
            self._run_model_ctx.set(None)
            self._stream_cb_ctx.set(None)
            self._reasoning_cb_ctx.set(None)
            self._thread_id_ctx.set("")

    @staticmethod
    def _approval_age_s(state: SynapseState) -> Optional[float]:
        """审批挂起已等待秒数（读 interrupt.requested_at）。

        无挂起 / 无时间戳 / 解析失败 → None（旧 checkpoint 兼容：视为不可判定，
        不触发超时，宁可永久等待也不误杀）。
        """
        intr = sp.get(state, INTERRUPT_KEY)
        if not intr:
            return None
        raw = intr.get("requested_at")
        if not raw:
            return None
        try:
            ts = datetime.fromisoformat(str(raw))
        except (ValueError, TypeError):
            return None
        if ts.tzinfo is None:
            # 防御：理论上 _now_iso 总带时区
            ts = ts.replace(tzinfo=timezone.utc)
        return max(0.0, datetime.now(timezone.utc).timestamp() - ts.timestamp())

    def _approval_timed_out(self, state: SynapseState) -> bool:
        """挂起审批是否已超过 SA_HITL__APPROVAL_TIMEOUT_S（0=关闭，永不超时）。"""
        ttl = float(get_config().hitl.approval_timeout_s or 0)
        if ttl <= 0:
            return False
        age = self._approval_age_s(state)
        return age is not None and age >= ttl

    def _clear_pending_approval(self, state: SynapseState) -> None:
        """作废挂起审批：清 interrupt 与全部"待审批/批次残留"瞬态键（2026-09-11）。

        键集与 route_approval reject 分支保持一致——两条路径（用户显式 reject /
        超时自动 reject）必须清同一批，否则被拒批次的 _deferred_calls 会在后续
        轮次被 tool_node 静默执行。
        """
        sp.pop(state, INTERRUPT_KEY, None)
        sp.pop(state, TOOL_CALL_KEY, None)
        sp.pop(state, KEY_DEFERRED_CALLS, None)
        sp.pop(state, KEY_PENDING_APPROVAL_NODE, None)
        sp.pop(state, KEY_PROGRAM_CALL_PENDING, None)
        state.tool_calls = None

    async def _parallel_subrun(self, parent_id: str, task: str, budget: int = 12) -> str:
        """U4: 并发子任务执行单元。为单个子任务构建独立子图（复用主图节点闭包，独立 SynapseState），
        跑至产出 final_output 后返回结果文本。子图禁用 HITL 挂起与流式上抛，避免卡死/污染主图。"""
        import uuid
        sub = SynapseState(
            thread_id=f"{parent_id}:sub:{uuid.uuid4().hex[:8]}",
            messages=[{"role": "user", "content": task}],
            max_steps=budget,
        )
        sp.set(sub, "_subgraph", True)  # 子图标志：禁用 HITL 挂起 + 流式 token 上抛
        fns = self._node_fns
        sub_app = SynapseGraph(state_schema=SynapseState, checkpoint_saver=None)
        sub_app.add_node("llm_node", fns["llm_node"])
        sub_app.add_node("tool_node", fns["tool_node"])
        if fns.get("verify_node"):
            sub_app.add_node("verify_node", fns["verify_node"])
        sub_app.add_node("final_node", fns["final_node"])
        sub_app.add_router("llm_node", fns["route_llm"])
        sub_app.add_router("tool_node", fns["route_tool"])
        if fns.get("route_verify"):
            sub_app.add_router("verify_node", fns["route_verify"])
        sub_app.set_entry_point("llm_node")
        try:
            res = await sub_app.run(sub)
            out = res.final_output
            if not out:
                for m in reversed(res.messages):
                    if m.get("role") == "assistant" and m.get("content"):
                        out = m["content"]
                        break
            return out or "(子任务无结果)"
        except Exception as exc:  # noqa: BLE001 - 单路失败不影响其他并行路
            return f"[子任务运行失败] {task}: {type(exc).__name__}: {exc}"

    def _load_graph_spec(self) -> dict:
        """U5: 加载图拓扑配置。优先读取 app/graph_config.json；缺失/解析失败则用内置默认。

        拓扑（节点/边/router）由此定义；handler 因是闭包无法纯 JSON 序列化，
        故由代码/技能注册（详见 _build_graph 内的 _HANDLERS 映射），符合 LangGraph 式
        「配置描述拓扑 + 代码注册行为」的行业标准折中。技能可通过改写 graph_config.json
        的 nodes/edges 段调整图结构（handler 需在 _HANDLERS 中预注册）。
        """
        default_spec = {
            "version": 1,
            "entry_default": "planner_node",
            "entry_no_plan": "llm_node",
            "nodes": [
                {"id": "planner_node", "handler": "planner_node", "router": "route_planner"},
                {"id": "llm_node", "handler": "llm_node", "router": "route_llm", "max_retries": 1},
                {"id": "approval_node", "handler": "approval_node", "router": "route_approval"},
                {"id": "tool_node", "handler": "tool_node", "router": "route_tool"},
                {"id": "verify_node", "handler": "verify_node", "router": "route_verify", "condition": "verification"},
                {"id": "fan_node", "handler": "fan_node", "router": "route_fan"},
                {"id": "final_node", "handler": "final_node"},
            ],
            "edges": [],
            "extensions": [],
        }
        try:
            import json as _json
            from pathlib import Path as _Path
            p = _Path(__file__).resolve().parent / "graph_config.json"
            if p.exists():
                with p.open(encoding="utf-8") as _f:
                    spec = _json.load(_f)
                if isinstance(spec, dict) and "nodes" in spec:
                    return spec
        except Exception as exc:  # noqa: BLE001 - 配置不可用时回退默认，不阻塞引擎启动
            logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
        return default_spec


    def _finalize(self, thread_id: str, state: SynapseState) -> Dict[str, Any]:
        """收尾：落盘 + 记忆反馈 + 情景快照 + 产物登记 + 组装结果字典。

        ⚠ 2026-09-04 事故修复：本方法曾被突触删除脚本误截断，result 字典丢失导致
        run() 返回 None → server `result.get("pending")` 抛 NoneType.get，前端先看到
        流式答案再被错误覆盖。**本方法必须返回一个 dict**（结果契约）。
        """
        self.sessions[thread_id] = state  # 保留多轮上下文（含挂起态）
        self._autosave_long_task(thread_id, state)  # 未完结任务 → 长程任务存档（可续跑）
        session_io.persist_session(self, thread_id, state)  # 落盘 SQLite（长程任务跨重启恢复）
        intr = sp.get(state, INTERRUPT_KEY)
        # 睡眠巩固（记忆动态平衡）：每 20 次任务触发一次整理。
        # 三个维护动作（巩固 / LLM 归档 / 蒸馏技能淘汰）各自独立 try：
        # 任一失败不得连累其余（2026-09-11：prune 接活时发现 consolidate 抛错
        # 会把后续两个后台维护整体跳过）。
        self._task_count = getattr(self, "_task_count", 0) + 1
        if self._task_count % 20 == 0:
            try:
                self._memory.consolidate()
            except Exception as exc:  # noqa: BLE001
                logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                # M5.5 主题归档（后台，一次便宜 LLM 调用；失败静默零损害）
                _t = loop.create_task(self._distill_memories())
                self._bg_tasks.add(_t)
                _t.add_done_callback(self._bg_tasks.discard)

                # 蒸馏技能"出"端维护（2026-09-11 接活 prune_distilled）：
                # 超上限淘汰最久未用 / 闲置 30 天且从未命中的 source=distill
                # 技能。后台线程跑文件删除，失败零损害，不影响主交付。
                async def _prune_skills() -> None:
                    try:
                        from app import skills_lib
                        n = await asyncio.to_thread(skills_lib.prune_distilled)
                        if n:
                            print(f"[skills] 蒸馏技能淘汰 {n} 个（上限/闲置策略）", flush=True)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)

                _tp = loop.create_task(_prune_skills())
                self._bg_tasks.add(_tp)
                _tp.add_done_callback(self._bg_tasks.discard)
        # 记忆反馈（记忆即决策·闭环）：正常产出 +0.5 强化，无产出 -1 衰减，score<=0 自动淘汰
        # 审批挂起（intr）不衰减：任务只是暂停等用户确认，不是记忆的错
        mem_ids = state.used_memories or []
        if mem_ids and not intr:
            has_reply = bool(state.final_output) or any(
                m.get("role") == "assistant" and m.get("content") for m in state.messages
            )
            delta = -1.0 if not has_reply else 0.5
            for mid in mem_ids:
                self._memory.feedback(mid, delta)
        # 超级进化记忆 · 第 1 层：原文自动存档（FTS5 全文检索，零 LLM 成本）
        try:
            n = self._transcripts.log_messages(thread_id, state.messages)
            if n:
                print(f"[transcript:{thread_id[-8:]}] 新增 {n} 条原文存档", flush=True)
        except Exception as exc:  # noqa: BLE001 - 存档失败不影响主流程
            print(f"[transcript] 存档异常: {type(exc).__name__}: {str(exc)[:200]}")
        if intr:
            return {
                "pending": True,
                "thread_id": thread_id,
                "task": intr.get("task"),
                "tool_call": intr.get("payload", {}).get("tool_call"),
            }
        # 情景层：会话快照（描述性 digest，零 LLM 成本）——存"发生了什么"，
        # 不存"该怎么做"（教训式自学习已于 09-03 整体砍除）。
        try:
            _last_req = next((m.get("content", "") for m in reversed(state.messages)
                              if m.get("role") == "user"), "")
            _tools_seq = " → ".join((state.tools_used or [])[:6]) or "无工具"
            _outcome = "完成" if state.final_output and not state.error else (
                "中断" if state.error or sp.get(state, "_truncated") else "无产出")
            self._memory.add_scene(thread_id, f"请求：{_last_req[:120]}｜工具：{_tools_seq}｜结果：{_outcome}")
        except Exception as exc:  # noqa: BLE001 - 情景落盘失败不影响交付
            logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
        # 会话提炼（P0 记忆漏斗）：后台 cheap LLM 抽 0~2 条事实/偏好——用户断言直入
        # user 事实、推断走候选，节流+信号闸控成本，失败零损害（绝不阻塞返回）。
        # 去重：本轮 AI 已主动调用 remember 工具写入记忆 → 跳过后台蒸馏，避免重复/conflict。
        _used_remember = "remember" in (state.tools_used or [])
        if not _used_remember:
            try:
                _loop = asyncio.get_running_loop()
                _t = _loop.create_task(self._maybe_distill_conversation(
                    thread_id, _last_req or "", state.final_output or ""))
                self._bg_tasks.add(_t)
                _t.add_done_callback(self._bg_tasks.discard)
            except RuntimeError:
                pass
        else:
            self._distill_log(f"SKIP remember_already_used thread={thread_id[-8:]}")
        # 产物登记：终回复中的代码块（type=code）
        try:
            _reg_code_artifacts(thread_id, state.final_output or "")
        except Exception as exc:  # noqa: BLE001 - 采集失败不影响主流程
            logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
        # —— 节点失败兜底（机制层，2026-09-06）——
        # llm_node 等 non-retryable 失败（服务商内容审核 400 / 网络中断 / 限流）在
        # core._execute_node 被吞进 state.error 后，final_output 常为空（final_node 未
        # 跑到）或残存原始工具输出——绝不把「空答复/工具转储」静默当回答甩给用户
        # （diag-crypto-p3 实测：HTTP 400 sensitive → final_output=None → reply=None，
        # 前端表现为"问了没回答"）。组装如实失败答复：错误 + 进展 + 可执行建议。
        # 收窄条件：仅 final_output 缺失/工具转储时合成——HITL 用户拒绝（Human
        # rejected）等已有正常回复的错误语义保留原样，不被通用话术覆盖。
        _fo = state.final_output or ""
        if state.error and (not _fo.strip() or _fo.lstrip().startswith(("<untrusted_data>", "{", "["))):
            _err_short = str(state.error).split("]: ", 1)[-1] if "]:" in str(state.error) else str(state.error)
            _took = " → ".join((state.tools_used or [])[:6]) or "无"
            _prev = ""
            for _m in reversed(state.messages):
                if _m.get("role") == "assistant" and _m.get("content") and not _m.get("tool_calls"):
                    _prev = _m["content"]
                    break
            if "Human rejected" in str(state.error) or "rejected" in str(state.error).lower():
                # HITL 用户拒绝 ≠ 引擎错误：如实确认"已拒绝"，不套通用失败话术。
                # （此前该路径 reply=None → 前端空回复，同为"问了没答"）
                state.final_output = (f"已按你的要求拒绝执行该操作"
                                      f"{('（' + _err_short.split('rejected', 1)[-1].strip(' :()')[:120] + '）') if 'rejected' in _err_short else ''}。"
                                      "如需重新执行请再次说明。")
            else:
                _lines = ["⚠️ 引擎中途出错，未能生成最终答复。",
                          f"- 错误：{_err_short[:260]}",
                          f"- 已执行 {state.step_count} 步，工具：{_took}"]
                if _prev:
                    _lines.append(f"- 出错前进展：{_prev[:180]}")
                _lines.append("- 建议：重发一次；若持续失败可在「模型配置」切换模型，或把问题拆小后重试。")
                state.final_output = "\n".join(_lines)
        # 无错误但 final_output 为空：agent 调完工具后最终节点没产出文本，
        # 从 messages 取最后一条有内容的 assistant 消息兜底（避免前端空回复）
        if not state.error and not (state.final_output or "").strip():
            for _m in reversed(state.messages):
                if _m.get("role") == "user":
                    break  # 不跨轮
                if _m.get("role") != "assistant":
                    continue
                _c = _m.get("content")
                if isinstance(_c, list):
                    _c = "".join(p.get("text", "") for p in _c if isinstance(p, dict) and p.get("type") == "text")
                if _c and str(_c).strip() and not _m.get("tool_calls"):
                    state.final_output = str(_c)
                    break
        # 最终兜底：任何路径都没产出文本时，给用户一个明确的空回复说明，
        # 而不是静默返回空字符串导致前端空气泡（"问了没答"）。
        if not (state.final_output or "").strip():
            _tools = state.tools_used or []
            _steps = state.step_count or 0
            if _tools:
                state.final_output = (
                    f"（本轮执行了 {_steps} 步、调用了 {len(_tools)} 个工具"
                    f"：{'、'.join(_tools[:5])}{'…' if len(_tools) > 5 else ''}，"
                    "但模型未产出最终文本回复。可尝试追问「总结一下结果」或重发。）"
                )
            else:
                state.final_output = "（模型未返回内容，请重试或切换模型后再试。）"
        return {
            "reply": state.final_output,
            "tools_used": state.tools_used,
            "tool_calls": state.tool_calls_log,  # 逐次调用明细：工具调用成功率统计源
            "images": list(dict.fromkeys(state.generated_images)),  # 去重，前端画廊
            "thinking_logs": state.thinking_logs,
            "step_count": state.step_count,
            "memories_used": len(mem_ids),  # 本轮注入的记忆条数（记忆即决策·前端可见）
            # 机制徽标（前端回合 meta）：技能使用 / 引擎提醒
            "skills_used": list(dict.fromkeys(state.skills_used)),
            "engine_warns": sp.get(state, ENGINE_WARNS_KEY, []),
            "plan": [dict(p) for p in (state.plan or [])],  # T5 计划卡片数据源
            "prompts_version": _prompts_version(),  # 提示词版本进 trace（可回溯）
            # 真实 LLM A/B 指标（整轮累计，非单次）+ 缓存命中遥测
            "total_tokens": state.total_tokens,
            "input_tokens": state.input_tokens,
            "cache_read_tokens": state.cache_read_tokens,
            "cache_creation_tokens": state.cache_creation_tokens,
            "cache_hit_rate": (
                round(state.cache_read_tokens /
                      state.input_tokens, 4)
                if state.input_tokens else 0.0
            ),
            # A2A 委派转录：远程 Agent 协作对话（已结构化），前端内联展开块渲染
            "a2a_delegations": sp.get(state, "_a2a_delegations", []),
            # 工具 TTL 缓存命中数（本轮）：前端可见的成本优化徽标
            "tool_cache_hits": sp.get(state, "_tool_cache_hits", 0),
        }

    def tool_specs(self) -> List[Dict[str, Any]]:
        """已注册工具清单（供前端展示，含来源分组与激活状态）。

        2026-09-07：追加 SLOW_TOOL_HINT 和 TOOL_USAGE_HINT 警告，与 LLM 注入保持一致。
        """
        # 当前模式下各工具是否需要人工审批（反映 hitl_mode 而非仅敏感名单）
        if self.hitl_mode == "full":
            needs = lambda _n: False
        elif self.hitl_mode == "strict":
            needs = lambda _n: True
        else:
            needs = lambda n: n in self.sensitive
        # 按名称字母排序：稳定、可预测，不做固定优先级干预
        sorted_tools = sorted(
            self.registry.list_tools(),
            key=lambda s: s.name
        )
        result = []
        for s in sorted_tools:
            # 把警告放在描述前面，避免被截断
            prefix = ""
            if s.name in self.SLOW_TOOL_HINT:
                prefix += self.SLOW_TOOL_HINT[s.name] + " "
            if s.name in self.TOOL_USAGE_HINT:
                prefix += self.TOOL_USAGE_HINT[s.name] + " "
            desc = prefix + s.description
            result.append({
                "name": s.name,
                "description": desc[:150],  # 增加截断长度，确保警告可见
                "sensitive": s.name in self.sensitive,
                "needs_approval": needs(s.name),
                "source": s.source or "local",
                "priority": s.priority,
                "active": (
                    self.active_groups is None
                    or s.source is None
                    or s.source in self.active_groups
                ),
            })
        return result

    def set_active_groups(self, groups: Optional[List[str]]) -> List[str]:
        """设置按需加载的工具组白名单（真实生效，跨会话全局）。

        None/空列表 = 全量注入；非空列表 = 仅注入这些组。返回生效后的组清单。
        """
        self.active_groups = set(groups) if groups else None
        return sorted(self.active_groups) if self.active_groups else []

    def set_thread_no_plan(self, thread_id: str, skip: bool = True) -> None:
        """设置该线程是否跳过 planner 预规划（协作 agent 角色明确，无需拆子任务）。"""
        if skip:
            self._thread_no_plan.add(thread_id)
        else:
            self._thread_no_plan.discard(thread_id)

    def set_thread_tool_groups(self, thread_id: str, groups: Optional[List[str]]) -> None:
        """线程级工具组覆盖（优先于全局 active_groups）。

        协作多智能体按角色收窄：groups=None 走全局（全量），groups=[] 仅本地工具，
        groups=["tavily"] 本地+tavily。普通聊天线程不调用此方法，不受影响。
        """
        if groups is None:
            self._thread_tool_groups.pop(thread_id, None)
        else:
            self._thread_tool_groups[thread_id] = set(groups) if groups else set()

    def set_max_steps(self, max_steps: int) -> int:
        """设置图执行步数熔断上限（防死循环）。对新会话生效，已存在会话不追溯。

        max_steps <= 0 时按 0 处理（图创建即报错，仅用于显式禁用）。
        """
        self.max_steps = max(1, int(max_steps))
        return self.max_steps

    def set_hitl_mode(self, mode: str) -> str:
        """设置 HITL 审批模式（前端可切换，即时生效，无需重启）。

        default=仅敏感工具审批 / full=全免审批 / strict=全部审批；非法值忽略。
        """
        if mode not in VALID_MODES:
            return self.hitl_mode
        self.hitl_mode = mode
        # 同步到图构建时缓存的 NodeContext：节点闭包读 ctx.hitl_mode，
        # 不回写则运行时切换不生效（需重启重建图）。
        _node_ctx = getattr(self, "_node_ctx", None)
        if _node_ctx is not None:
            _node_ctx.hitl_mode = mode
        return self.hitl_mode

    def _apply_adapter_sensitive(self, adapter: "MCPToolAdapter") -> set:
        """把 adapter 在 mcp.json 声明的敏感工具并入审批名单（2026-09-11 Bug4）。

        自定义 MCP 的写操作工具不在硬编码 DEFAULT_SENSITIVE 内；adapter
        register_to_synapse 后 sensitive_applied 为实际注册成功且被标记的名字。
        start / 热挂载 / 重连三条注册路径统一经此生效，前端工具清单的
        sensitive/needs_approval 随之自动反映。
        """
        applied = set(getattr(adapter, "sensitive_applied", None) or set())
        if applied:
            self.sensitive |= applied
        return applied

    async def _try_reconnect_dead_adapters(self) -> None:
        """死组自动恢复：每个 _run_impl 开头调用。

        两类候选，统一 30s 节流（距上次失败/尝试）：
        1. 运行中崩溃的 adapter（在 _adapter_by_source，组被 _dead_groups 判定下线）；
        2. 启动即失败的 adapter（_adapter_start_failed，从未注册过工具）。
        成功：按注册表里该 source 的**旧工具名**注销（不能用 reconnect 后的新
        _tools——server 工具集变化时旧名会残留），再注册新清单，清零全部失败计数。
        失败：保持下线，下一轮再试。并发防护：多会话同时 run 时同一 adapter
        只允许一个重连尝试。
        """
        now = time.time()
        candidates: Dict[str, MCPToolAdapter] = {}
        for source in self._dead_groups():
            a = self._adapter_by_source.get(source)
            if a is not None:
                candidates[source] = a
        candidates.update(self._adapter_start_failed)
        if not candidates:
            return
        for source, adapter in candidates.items():
            if source in self._adapter_reconnecting:
                continue  # 另一会话的 run 正在重连该 adapter
            last_fail = self._adapter_last_failure.get(source, 0)
            if now - last_fail < 30:
                continue  # too soon, wait for next round
            self._adapter_last_failure[source] = now  # throttle: mark attempt time
            self._adapter_reconnecting.add(source)
            try:
                # 旧工具名以注册表实际归属为准（reconnect 后 adapter._tools 已是新清单）
                old_names = [s.name for s in self.registry.list_tools() if s.source == source]
                ok = await adapter.reconnect()
                if not ok:
                    continue
                for tname in old_names:
                    try:
                        self.registry.unregister(tname)
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    adapter.register_to_synapse(self.registry)
                    self._apply_adapter_sensitive(adapter)
                except Exception as _e:  # noqa: BLE001
                    logger.warning(f"[mcp] re-register failed after reconnect ({source}): {_e}")
                    continue
                # 恢复成功：转入活动映射，清除失败计数（per-thread + 全局）与节流时间戳
                self._adapter_by_source[source] = adapter
                self._adapter_start_failed.pop(source, None)
                if adapter not in self._adapters:
                    self._adapters.append(adapter)
                self._adapter_last_failure.pop(source, None)
                self._global_group_failures.pop(source, None)
                for tid in list(self._group_failures.keys()):
                    self._group_failures[tid].pop(source, None)
                logger.info(f"[mcp] adapter '{source}' recovered, tools re-registered")
            finally:
                self._adapter_reconnecting.discard(source)

    # ============ Agent 即编译器：路由前置 ============
    # 设计：结构化请求 → 命中已注册程序 → 物化程序拓扑并运行（build_graph 已修
    # clobber，程序拓扑真正生效）→ 运行后还原默认图，保证后续 chit-chat 正常。
    # 默认 enable_program_routing=True → 未命中已注册程序时仍走既有 loop，零行为变化；
    # 仅命中（关键词/正则/@program 指令）才接管走编译路径（宁缺毋滥）。

