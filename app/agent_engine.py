"""agent_engine.py — 把 SynapseAgent 组装为「真实工具 Agent」服务端引擎。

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

import asyncio
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("synapse_agent.agent_engine")

# 会话持久化默认库（项目根；测试经 conftest 隔离到临时目录防串台）
_DEFAULT_CHECKPOINT_DB = str(Path(__file__).resolve().parents[1] / "synapse_checkpoints.db")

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
from app.mcp_adapter import MCPToolAdapter
from app.mcp_servers import build_adapters, load_env
from app.memory_store import MemoryStore, TRUSTED_SOURCES
from app.transcript_store import TranscriptStore
from app.builtin_tools import extract_image_urls  # 生图结果链接收集（builtin_tools re-export自 image_backends）
from app.hitl_config import load_hitl, VALID_MODES
from app import skills_lib  # SKILL.md 技能库（L0 索引 / L1 加载，渐进式）
from app import artifacts  # 产物登记册：终回复代码块采集

# 终回复代码块采集（产物 type=code）：提取 ```lang ... ``` 围栏，去噪 + 去重
_CODE_BLOCK_RE = re.compile(r"```(\w*)\n(.*?)```", re.S)


def _reg_code_artifacts(thread_id: str, text: str) -> None:
    """从最终回复提取代码围栏登记为产物。

    B（收紧）：仅收**带语言标签**且 **≥5 行**的围栏——无标签的示意图/伪代码
    （如 '第 1 轮: [Sys] → 算 KV' 这类讲解用 ASCII 图）不再当产物。
    A（落盘）：snippet 同步写入 artifacts/code/ 实体文件，可下载（不再 DB-only）。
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
from app.write_ops import (  # 写/查询判定单一真源（引擎与 credit 共用）
    is_query_request as _is_query_request,
    is_write_action as _is_write_action,
)

# 默认敏感（写类）工具：触发人类审批
DEFAULT_SENSITIVE = {
    "write_file", "edit_file", "create_directory", "delete_file", "rename_file", "move_file", "copy_file",
    "create_repository", "create_issue", "create_or_update_file", "push_files",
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
    SYSTEM_PROMPT,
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
    _SEM_SIM_WINDOW, _SEM_SIM_FLOOR, _SEM_HIT_MIN, _SEM_LOCK_N, _SEM_LOCKED,
    _is_retrieval_tool as _is_retrieval_like_sem,
)
def _prompts_version() -> str:
    """当前提示词包版本（惰性导入防循环依赖）。"""
    try:
        from app.prompts import PROMPTS_VERSION
        return PROMPTS_VERSION
    except Exception:  # noqa: BLE001
        return "unknown"


class ToolAgent:
    """真实工具 Agent：连接 MCP Servers → 注册工具 → 组装图 → run/resume 多轮会话。"""

    def __init__(
        self,
        env: Optional[Dict[str, str]] = None,
        *,
        which: str = "all",
        # 默认模型不再硬编码：None = 未指定，由调用方（server 侧）从 models.json 的
        # default_model 解析后传入，或由会话请求显式指定。避免"配置改了却仍走内置模型"。
        model: Optional[str] = None,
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
        _en = int(os.environ.get("SA_EXPLORE_NUDGE", "6"))
        self._explore_nudge_at = (_en, _en * 2) if _en > 0 else ()
        self.enable_planning = enable_planning  # 规划节点（Plan-and-Execute）；脚本化测试可关
        self.scene_hint = scene_hint  # 场景提示（系统1/2）：dialogue 跳过规划 / task 强制规划 / None 自适应
        self.enable_verification = enable_verification  # U2: tool 产出客观验证门（verify-then-commit）
        self.max_verifications = max_verifications  # U2: 单工具验证失败重试上限（防验证死循环）
        self._verify_hooks: Dict[str, Any] = {}  # U2: 工具专属客观校验钩子（name → fn(text)->str|None）
        # None=默认敏感名单；空集=全部放行（eval 受控环境用）；非空=自定义名单
        self.sensitive = sensitive_tools if sensitive_tools is not None else set(DEFAULT_SENSITIVE)
        # HITL 审批模式：default=仅敏感工具审批 / full=全免审批 / strict=全部审批（前端可切换）
        self.hitl_mode = hitl_mode if hitl_mode in VALID_MODES else load_hitl()
        # 按需加载：None/空 = 全量注入；否则每轮只注入 active_groups 组的工具 schema。
        # 默认全量（2026-09-03 用户要求：不设启动白名单，全部工具组默认可见可用）；
        # 用户在前端关闭某组时经 /api/groups 落盘，该选择跨重启保持。
        self.active_groups = set(active_groups) if active_groups else None
        self.max_tool_result_chars = max_tool_result_chars
        self.max_context_tokens = max_context_tokens  # LLM 调用前 token 预算（超限触发渐进压缩）
        self._tool_stop_locks: Dict[str, str] = {}  # 失败止损硬锁：per-thread 隔离（thread_id → 锁定的工具名）
        # 工具结果短 TTL 缓存：同工具+同参数的只读调用在 TTL 内直接回缓存（砍重复回读空转轮）。
        # TTL 默认 30s（SA_TOOL_CACHE_TTL 覆盖，0=关闭）；缓存逻辑在 graph_runtime.tool_node。
        # LRU 工具缓存（2026-09-02 审计修复：原为"满 400 一把梭 clear"——命中率脉冲式
        # 归零；改 OrderedDict 淘汰最旧 + 命中挪尾，容量内持续保温）
        self._tool_cache: "OrderedDict[str, Any]" = OrderedDict()  # {key: (expire_ts, ToolResult)}
        self._tool_cache_ttl = float(os.environ.get("SA_TOOL_CACHE_TTL", "30"))
        # 长期记忆（记忆即决策）：Agent 主动 remember() 写入，检索注入，反馈分驱动遗忘
        self._memory = memory if memory is not None else MemoryStore(memory_path or "memory.db")
        # 语义检索装配（M5 混合检索）：本地 Ollama 嵌入，不可用自动旁路
        try:
            from app.embed_client import make_embed_fn
            _fn = make_embed_fn()
            if _fn:
                self._memory.set_embed_fn(_fn)
                # 模型加载（首次 1~3s）挪到后台线程，不卡首次检索
                threading.Thread(target=_fn.preload, daemon=True,
                                 name="embed-preload").start()
        except Exception:  # noqa: BLE001 - 装配失败退回纯 FTS5
            pass
        # 超级进化记忆 · 第 1 层：原文存档（transcripts.db，FTS5 全文检索，独立 DB 可单独清理）
        # SA_TRANSCRIPTS_DB（体验副本/隔离实例用）优先——否则副本会共用主实例的原文存档
        self._transcripts = TranscriptStore(
            os.environ.get("SA_TRANSCRIPTS_DB")
            or (os.path.join(os.path.dirname(memory_path) or ".", "transcripts.db")
                if memory_path else "transcripts.db")
        )

        self.registry = ToolRegistry(name="agent")
        # SA_DISABLE_TOOLS=逗号分隔工具名：注册期直接过滤（体验副本/受限实例用，
        # 禁用工具不进 schema 模型不可见——比调用点拦截更彻底）
        _disabled = {t.strip() for t in os.environ.get("SA_DISABLE_TOOLS", "").split(",") if t.strip()}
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
                lines.append(f"- [{m['kind']}/{label}] {m['content']}")
            return "\n".join(lines)

        recall.__name__ = "recall"  # type: ignore[attr-defined]
        recall.__qualname__ = "recall"  # type: ignore[attr-defined]
        self.registry.register(recall)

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
        self._thread_id_ctx: ContextVar = ContextVar("thread_id", default="")
        self._adapters: List[MCPToolAdapter] = []
        self._start_lock = asyncio.Lock()  # start() 并发防抖（多线程 HTTP server 下防重复注册）
        # 会话级并发锁：同一 thread_id 的 run/resume 串行化（多线程 HTTP server 下并发请求竞态防护）
        self._thread_locks: Dict[str, asyncio.Lock] = {}
        self.app: Optional[SynapseGraph] = None
        # 会话持久化：SQLite saver（长程任务/重启恢复）；默认项目根 synapse_checkpoints.db，
        # 可传 checkpoint_path 隔离（测试用 tmp 防跨测试串台）
        self.saver = SQLiteCheckpointSaver(str(checkpoint_path or _DEFAULT_CHECKPOINT_DB))
        self._step_saver = MemoryCheckpointSaver()  # 图内每步快照（内存，快）
        self.sessions: Dict[str, SynapseState] = {}
        self._bg_tasks: set = set()  # 后台任务引用（轨迹经验提炼等，防 GC）
        # 后台任务治理（2026-09-02 审计修复）：无上限/无超时/无失败记录会导致
        # 大量结束请求瞬间堆积后台 task
        self._bg_sem: Optional[asyncio.Semaphore] = None   # 惰性创建（须在事件循环内）
        self._bg_max = int(os.environ.get("SA_MAX_BG_TASKS", "16") or 16)  # 后台任务并发上限
        self._bg_timeout = float(os.environ.get("SA_BG_TIMEOUT", "90") or 90)  # 单个后台任务超时（秒）
        self._bg_skipped = 0     # 因并发满被跳过的后台任务计数（可观测）
        self._bg_failures = 0    # 后台任务失败计数（不再静默丢弃）
        self.tracer = GraphTracer(echo=echo)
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
            for adapter in self._adapters:
                try:
                    await adapter.initialize()
                    adapter.register_to_synapse(self.registry)
                    ok.append(adapter)
                except Exception as exc:  # noqa: BLE001 - 单 server 失败跳过
                    print(f"[agent] server '{adapter.name}' 启动失败，跳过: {type(exc).__name__}: {str(exc)[:120]}")
            self._adapters = ok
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
    # 保留以兼容测试与脚本中 ``agent._trim_history()`` 等调用（行为等价，转调 session_io.xxx）。
    def _sanitize_messages(self, state):
        return session_io.sanitize_messages(state)

    def _trim_history(self, state, max_turns=8):
        # max_turns 为兼容旧调用保留，新实现用固定锚；传参忽略
        return session_io.trim_history(state)

    async def _compress_history(self, state, dropped):
        return await session_io.compress_history(self, state, dropped)

    async def _maybe_compress_budget(self, state, msgs):
        return await session_io.maybe_compress_budget(self, state, msgs)

    async def _restore_session(self, thread_id):
        return await session_io.restore_session(self, thread_id)

    def _prune_sessions(self, keep):
        return session_io.prune_sessions(self, keep)

    def _persist_session(self, thread_id, state):
        return session_io.persist_session(self, thread_id, state)

    async def close(self) -> None:
        for adapter in reversed(self._adapters):
            await adapter.close()
        self._started = False

    async def __aenter__(self) -> "ToolAgent":
        await self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    # ---------- 图组装 ----------

    def _catalog_prompt(self, thread_id: Optional[str] = None) -> str:
        """轻量工具目录：让模型知道存在哪些工具组。

        注意：目录文本字节必须完全稳定（不随 active/dead 状态变化），
        否则会切断 prompt-cache 前缀导致命中率塌方（见缓存优化 S1）。
        组是否激活/故障由 _build_tools 的 active/dead 过滤在工具 schema 层控制，
        不在此文本里表达。模型按需用 enable_tool_group 激活未启用组。
        """
        groups: Dict[str, List[str]] = {}
        for s in self.registry.list_tools():
            if s.source:
                groups.setdefault(s.source, []).append(s.name)
        if not groups:
            return ""
        lines = ["可用工具组（部分组默认未激活；如需使用某组的工具，请先调用 enable_tool_group 激活该组）："]
        for g in sorted(groups):
            tools = sorted(groups[g])
            lines.append(f"- {g}: {', '.join(tools)}")
        return "\n".join(lines)

    def _skill_directory(self) -> str:
        """技能目录预检（机制层技能意识）：把技能库目录注入首轮上下文。

        模型默认不主动 find_skill——它不知道库里有什么。目录给先验，
        命中任务用途即引导 find_skill → load_skill（从"模型自觉"变"机制行为"）。
        零 LLM 调用；技能库有生命周期（上限/闲置淘汰），不会无限膨胀。
        """
        try:
            from app import skills_lib
            items = sorted(
                (s for s in skills_lib.list_skills()
                 if s.get("name") and s.get("name") != "find_skill"),
                key=lambda s: (s.get("name") or ""))
            if not items:
                return ""
            lines = [f"- {s['name']}：{str(s.get('description') or '')[:160]}" for s in items]
            return ("技能库（当前可用技能。若当前任务命中某技能用途，请先 find_skill 检索确认，"
                    "再 load_skill 加载其完整指令，严格按技能流程执行；不要凭印象编造技能内容）：\n"
                    + "\n".join(lines))
        except Exception:  # noqa: BLE001
            return ""

    # 递归/全盘类重工具：默认不注入 tools 参数（模型看不到就不会误调），
    # 仅作目录提示；防大目录扫描卡死会话
    SLOW_TOOL_HINT = {
        "directory_tree": "（递归扫描整个目录树，目录大时很慢——单层查看请用 list_directory）",
        "search_files": "（全盘搜索，范围大时很慢——请先确认目标目录）",
        "search_files_recursive": "（全盘递归搜索，很慢——请先确认目标目录）",
    }

    # 使用线索（只追加说明，不剔除注入——区别于 SLOW_TOOL_HINT 的"默认不注入"）。
    # 2026-09-04：磁盘占用分析走专用只读工具组（disk），不要手写递归脚本——
    # 实测 powershell/code_exec 自写扫描易超时、权限静默失败、返回空结果，
    # 导致模型连换 8 种方法跑到 39 步。disk 组有界只读、显式报告截断/权限。
    TOOL_USAGE_HINT = {
        # disk 组（只读有界扫描）：大目录不限参数会撞 120s 超时——实测 C 盘根目录
        # 全扫两次超时 + shell 一次超时，占掉整轮 8 分钟墙钟里的大半。
        "summarize_directory_usage": "（大目录请先设 max_depth<=3 且 top_n<=20；"
                                     "C 盘根目录这类超大范围不限参数必超时。逐层下钻比一次扫全盘快得多）",
        "list_directory_entries": "（只列直接子项，目录很大时用分页参数，不要一次性拉全量）",
        "inspect_path": "（单路径探查：先看这个，再决定要不要 summarize）",
        "powershell": "（磁盘/目录大小统计与占用分析请用 disk 工具组：inspect_path / "
                      "list_directory_entries / summarize_directory_usage——有界只读、"
                      "约 25s 出结果；不要用 shell 自写递归统计脚本，易超时且权限静默失败）",
        "code_exec": "（磁盘/目录大小统计与占用分析请用 disk 工具组；沙箱环境变量被裁剪"
                     "（如 LOCALAPPDATA 不可用），不适合做全盘/大目录扫描）",
    }

    # 默认激活的核心工具组：仅常驻基础能力；其余组（github/browser/weather/fetch/a2a/...）
    # 按需经 enable_tool_group 加载。收窄默认注入的 Schema 体积（schema 是 input 大头，
    # 直接压缓存命中率），可显著提升前缀缓存命中率并减轻弱模型（v4-flash）被 100+ 工具淹没导致的误选。
    # 模型总能经 _catalog_prompt 发现全部工具名、并经 llm_node「无损兜底」自动激活，
    # 故功能无损。显式 set_active_groups(None) 仍表示全量注入。
    # （imagegen 组随生图 MCP server 一并移除：image_gen 已收编为内建常驻工具）
    DEFAULT_ACTIVE_GROUPS = ("local", "filesystem", "tavily", "context7")

    # 传输层故障特征（子进程崩溃/管道断/超时）——区别于普通参数/业务错误
    TRANSPORT_MARKERS = (
        "MCP request", "MCPRPCError", "超时", "Broken pipe", "ConnectionReset",
        "closed pipe", "I/O operation on closed", "EOF",
    )
    # 归一化补充特征（小写）：覆盖 asyncio.TimeoutError / 连接重置 / JSON 解码 /
    # 连接中断等消息形态——纯靠 TRANSPORT_MARKERS 精确子串会漏配导致已死 server 被反复调用
    _TRANSPORT_HINTS = (
        "mcp request", "mcp rpc error", "rpc error", "transport closed", "transport has closed",
        "broken pipe", "connectionreset", "connection reset", "connection reset by peer",
        "connectionaborted", "connectionabortederror", "connection error",
        "closed pipe", "i/o operation on closed", "eof", "eof while",
        "timeout", "timed out", "read timeout", "write timeout", "socket timeout",
        "jsondecodeerror", "json decode error", "unterminated string", "expect value",
        "invalid json", "failed to decode", "unexpected end of data",
        "cannot connect", "connection refused",
    )

    def _dead_groups(self, thread_id: Optional[str] = None) -> set:
        """获取已下线的工具组：per-thread 隔离 + 全局维度取并集（任一达到阈值即视为下线）。

        全局维度意义：MCP server 是**全局共享**的物理资源。若只按 per-thread 各自计 2 次，
        则 N 个会话要 N×2 次失败才全部下线，期间全是空转重试。
        """
        def _collect(per: Dict[str, Dict[str, int]]) -> set:
            result = set()
            for tf in per.values():
                result.update(g for g, n in tf.items() if n >= 2)
            return result

        result = _collect(self._group_failures)
        result.update(g for g, n in self._global_group_failures.items() if n >= 2)
        return result

    @staticmethod
    def _is_transport_failure(error: Optional[str]) -> bool:
        """判断错误是否为传输层故障（区别于参数/业务错误）。"""
        if not error:
            return False
        e = str(error)
        if any(m in e for m in ToolAgent.TRANSPORT_MARKERS):
            return True
        low = e.lower()
        return any(h in low for h in ToolAgent._TRANSPORT_HINTS)

    # 闲聊精简档工具集（planner 判定 needed=False 时启用）：记忆/HTTP/查库/会话信息，
    # 约 2k token（全量 131 工具 ≈27-30k）。模型调用集外工具时 llm_node 自动升级全量重发。
    _LITE_TOOL_NAMES = ("remember", "recall", "http_get", "http_post", "db_query",
                        "read_tool_output", "session_info", "estimate_tokens")

    def _build_tools(self, thread_id: Optional[str] = None,
                     lite: bool = False) -> List[Dict[str, Any]]:
        """本轮注入的工具列表：激活组完整 Schema + enable_tool_group 元工具。

        lite=True（闲聊精简档）：只注入核心内建 8 工具——planner 判定本请求无需
        规划/工具链时启用，纯闲聊轮省 ~25k token。模型若真需要集外工具，
        llm_node 的升级兜底会全量重发本轮（不丢能力）。

        重工具（SLOW_TOOL_HINT）默认剔除——模型看不到就不会误调，杜绝大目录
        递归扫描卡死会话；需要深度扫描时可另行启用。
        """
        if lite:
            lite_set = set(self._LITE_TOOL_NAMES)
            return [t for t in self.registry.to_openapi_functions(include=None)
                    if t["function"]["name"] in lite_set
                    and t["function"]["name"] not in self.SLOW_TOOL_HINT]
        include = self.active_groups
        if include is not None:
            include = set(include) - self._dead_groups(thread_id)  # 传输故障组自动下线
        tools = self.registry.to_openapi_functions(include=include)
        tools = [t for t in tools if t["function"]["name"] not in self.SLOW_TOOL_HINT]
        for t in tools:
            name = t["function"]["name"]
            if name in self.SLOW_TOOL_HINT:
                t["function"]["description"] += self.SLOW_TOOL_HINT[name]
            # 使用线索（只补描述，不剔除工具——与 SLOW_TOOL_HINT 的过滤语义分离）
            if name in self.TOOL_USAGE_HINT:
                t["function"]["description"] += self.TOOL_USAGE_HINT[name]
        if self.active_groups is not None:
            groups = sorted({s.source for s in self.registry.list_tools() if s.source})
            tools.append({"type": "function", "function": {
                "name": "enable_tool_group",
                "description": "激活一个工具组后，即可在该会话中调用该组的全部工具。",
                "parameters": {"type": "object", "properties": {
                    "group": {"type": "string", "enum": groups, "description": "要激活的工具组名"},
                }, "required": ["group"]},
            }})
        return tools

    # ---------- 会话运行 ----------

    def _lock_for(self, thread_id: str) -> asyncio.Lock:
        """获取 thread 级并发锁（同一会话的 run/resume 串行化，防多线程 HTTP server 竞态）。"""
        lock = self._thread_locks.get(thread_id)
        if lock is None:
            lock = asyncio.Lock()
            self._thread_locks[thread_id] = lock
        return lock

    async def run(
        self,
        thread_id: str,
        user_message: str,
        *,
        stream: bool = False,
        on_token: Optional[Callable[[str], None]] = None,
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        """处理一轮用户消息。返回 {reply} / {pending} / {error}。

        会话级并发锁：同一 thread_id 的并发请求排队执行（防 state 竞态/实例变量互踩）。
        """
        async with self._lock_for(thread_id):
            return await self._run_impl(
                thread_id, user_message, stream=stream,
                on_token=on_token, model=model,
            )

    async def _run_impl(
        self,
        thread_id: str,
        user_message: str,
        *,
        stream: bool = False,
        on_token: Optional[Callable[[str], None]] = None,
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        """处理一轮用户消息。返回 {reply} / {pending} / {error}。

        ``stream=True`` 时 LLM 增量 token 经 ``on_token``（同步回调，工作线程执行）
        实时上抛——只上抛最终回答轮的文本增量，工具调用轮不流式。
        """
        if self.app is None:
            return {"error": "引擎未初始化（start() 未调用）"}
        state = self.sessions.get(thread_id)
        if state is None:
            # 从持久化恢复（长程任务：重启后消息历史/挂起态仍在）
            state = await session_io.restore_session(self, thread_id)
        elif state.scratchpad.get("_interrupt"):
            return {"error": f"thread '{thread_id}' 处于挂起状态，请先审批（/api/resume）"}
        else:
            state.max_steps = self.max_steps  # 运行时同步最新步数上限（set_max_steps 即时生效）
        # 中断/取消后可能残留未配对 assistant(tool_calls)，下次喂给 LLM 会 400；
        # 无论窗口是否裁剪都先做一轮尾部清理。
        session_io.sanitize_messages(state)
        dropped = session_io.trim_history(state)
        self._stream_cb_ctx.set(on_token if stream else None)
        self._run_model_ctx.set(model or self.model)
        self._thread_id_ctx.set(thread_id)
        # 会话级依赖注入：session_info 等 ctx 工具经 ContextVar 读本线程状态
        # （ctx.model 曾在此被赋值共享 ToolContext——并发会话交叉覆盖 + 无消费方
        # （session_info 已直接读 _run_model_ctx），已删除，竞态根除）
        # 步数熔断按「单轮任务」计：清零历史累计，避免 thread 用久后 step_count
        # 跨轮/跨重启累积到 max_steps 导致该会话永久熔断（multi-day 持久化引入的回归）。
        # 挂起续跑（resume）不改 step_count，同一任务的续跑仍受总步数约束防死循环。
        state.step_count = 0
        # U1/U3: 新一轮重置重规划预算与连续失败计数（防跨轮累计锁死）
        state.scratchpad["_replan_count"] = 0
        state.scratchpad["_compress_count"] = 0  # 压缩/重置计数按单轮任务清零
        state.scratchpad["_tool_fail_streak"] = 0
        # U2: 重置验证门计数与残留标志
        state.scratchpad["_verify_attempts"] = 0
        state.scratchpad.pop("_verify_issue", None)
        state.scratchpad.pop("verify_warnings", None)
        # 清理上轮产物字段，避免跨轮/跨窗口污染（如 generated_images 被持久化后，
        # 新窗口继续同一 thread 时把旧图再次当成本轮产物返回）。
        # 注意：_decisions_taken/_tool_seq 必须逐轮清理——前者不清理会把上轮决策
        # 样本重复记进本轮成败归因（信用表失真），后者不清理会让异常序列检测
        # 把历史轮调用算进"最近4次/累计8次"造成跨轮误报误锁。
        # 同批跨轮泄漏（第二批）：_refusal_checked/_hallucination_checked 是
        # first-turn-only 纠正开关；
        # total_tokens/input_tokens/cache_* 是"本轮"指标，跨轮累积即口径错误；
        # used_memories 残留会让上轮记忆在本轮重复收 feedback。
        for _turn_key in (
            "generated_images", "tools_used", "tool_calls_log", "thinking_logs",
            "skills_used", "_rules_count", "_engine_warns", "_credit_note",
            "_truncated", "anomaly_warning", "_lite_tools", "_empty_yield_streak",
            "_a2a_delegations", "_tool_tokens", "_quality_nudges", "_refusal_addressed",
            "_tool_seq",
            "total_tokens", "input_tokens",
            "cache_read_tokens", "cache_creation_tokens", "used_memories",
            "_hallucination_checked",
            "_unverified_answer", "plan_incomplete",
            "_tool_cache_hits", "_explore_reads",
            "_budget_hit",
        ):
            state.scratchpad.pop(_turn_key, None)
        try:
            # 历史摘要压缩：裁剪掉早期对话时，用一次 LLM 调用把要点提炼成摘要，
            # 后续轮注入——省 token 同时不丢早期信息（目标/路径/结论/未完成项）
            if dropped:
                try:
                    await session_io.compress_history(self, state, dropped)
                except Exception as exc:  # noqa: BLE001 - 压缩失败不影响主流程
                    logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
            state.messages.append({"role": "user", "content": user_message})
            # 用户指令/偏好确定性捕获（引擎级，不依赖模型自觉调 remember）：
            # 带行为范围的指令（以后/你应该/回答必须…）与显式偏好（我喜欢/我习惯）
            # 直接 source=user 入库，原话即 evidence；当轮请求（"你可以帮我查下"）不触发。
            try:
                from app.memory_store import capture_user_directive
                _cap = capture_user_directive(user_message)
                if _cap:
                    self._memory.add("preference", _cap, importance=4,
                                     source="user", evidence=_cap)
                    print(f"[memory:{thread_id[-8:]}] 捕获用户指令/偏好（source=user）：{_cap[:60]}", flush=True)
            except Exception as exc:  # noqa: BLE001 - 捕获失败不影响主流程
                logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
            final = await self.app.run(state)
            return self._finalize(thread_id, final)
        except asyncio.CancelledError:
            # 用户点击"停止"：当前节点可能已生成 assistant(tool_calls) 但还没执行 tool_node。
            # 若不清理，残留消息下次请求会触发 LLM 400。清理后落盘，再向上传播取消信号。
            session_io.sanitize_messages(state)
            state.scratchpad.pop("tool_call", None)
            state.scratchpad.pop("tool_calls", None)
            state.scratchpad.pop("_node_detail", None)
            session_io.persist_session(self, thread_id, state)
            raise
        except MaxStepsExceededError:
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
            _pending = [s for s in (state.scratchpad.get("plan") or [])
                        if isinstance(s, dict) and not s.get("done")]
            hint = (f"\n\n⚠ 已达本轮最大执行步数（{self.max_steps}），任务未完整结束。"
                    + (f"进度已存档：剩 {len(_pending)} 步未完成——回复「继续」即可带着"
                       "全新步数预算从断点接着跑（无需重头开始）。" if _pending else
                       "回复「继续」可从断点续跑（或设置面板调大「最大步数」后重跑）。"))
            state.final_output = (last + hint) if last else (
                f"⚠ 已达最大执行步数（{self.max_steps}），任务未完成。"
                "回复「继续」可从断点续跑。")
            state.scratchpad["_truncated"] = True  # 任务级失败信号：超限强制截断 = 任务未完成
            return self._finalize(thread_id, state)
        finally:
            self._stream_cb_ctx.set(None)
            self._run_model_ctx.set(None)
            self._thread_id_ctx.set("")  # 2026-09-02 审计修复：thread_id 此前漏清

    def _active_model(self) -> str:
        """当前轮次使用的模型名（/api/chat 传入覆盖，否则引擎默认）。"""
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
            except Exception:  # noqa: BLE001 - 后台任务失败不影响主流程，只计数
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
        if self.app is None:
            return {"error": "引擎未初始化"}
        state = self.sessions.get(thread_id)
        if state is None or "_interrupt" not in state.scratchpad:
            return {"error": f"thread '{thread_id}' 无挂起状态"}
        self._run_model_ctx.set(model or self.model)
        self._thread_id_ctx.set(thread_id)
        try:
            final = await self.app.resume(state, decision=decision, note=note)
            return self._finalize(thread_id, final)
        finally:
            # 三个 ContextVar 全部复位（此前只复位 model——thread/stream 残留会
            # 泄漏到同一 task 的后续代码）
            self._run_model_ctx.set(None)
            self._stream_cb_ctx.set(None)
            self._thread_id_ctx.set("")

    def _objective_verify(self, tool_name: str, text: str) -> Optional[str]:
        """U2: 对工具产出做确定性客观校验，返回问题描述或 None（通过）。

        纯规则、零 LLM 调用——避免 verify_node 引入额外推理开销与主观漂移：
        - 空结果；声明为 JSON 但解析失败；强错误标记（Traceback/exit code 1/Exception 等）。
        可通过 ``self._verify_hooks[tool_name] = fn(text)->str|None`` 扩展工具专属校验
        （如 code_exec 跑语法检查）。"""
        if not text or not text.strip():
            return "工具返回空结果"
        stripped = text.strip()
        if stripped[0] in ("{", "["):
            try:
                json.loads(stripped)
            except (ValueError, json.JSONDecodeError):
                return "返回内容声明为 JSON 但解析失败"
        # 强错误标记（刻意避开正常文本里的 "Error" 一词，仅匹配确定性失败信号）
        strong = ("Traceback (most recent call last)", "exit code 1", "Exception raised",
                  "FAILED", "Error:", "error:", "ERROR:")
        if any(m in text for m in strong):
            return "输出含执行失败标记"
        hook = self._verify_hooks.get(tool_name)
        if hook:
            return hook(text)
        return None

    def _check_anomaly(self, state: SynapseState, tool_name: str, ok: bool = True,
                       args: Optional[dict] = None) -> None:
        """异常序列检测（ASI10 防失控循环）：同一工具连续成功/失败调用无进展 → 注入
        警告让模型换路或收尾；失败重试循环比成功循环更危险，连续 3 次失败即强警告。

        注意：本方法只负责注入 anomaly_warning 软提示，不直接操作 _force_replan。
        重规划触发统一在 route_tool 中根据 _tool_fail_streak 阈值判断。
        """
        seq = state.scratchpad.setdefault("_tool_seq", [])
        seq.append((tool_name, ok))
        warn = None
        # 最近 4 次全为同一工具（多为成功调用）→ 无进展
        last4 = seq[-4:]
        if len(last4) >= 4 and all(t[0] == tool_name for t in last4):
            total = sum(1 for t in seq if t[0] == tool_name)
            warn = (f"检测到连续 {total} 次调用「{tool_name}」仍未取得进展。"
                    "请立即停止当前做法：换一种策略、检查参数是否正确，"
                    "或直接向用户说明无法完成，不要再重复调用该工具。")
        # 同一工具连续失败 ≥3 次 → 强警告 + 引擎硬锁（下次调用直接拒绝执行）
        elif not ok and len(seq) >= 3 and all(t[0] == tool_name and not t[1] for t in seq[-3:]):
            fail_n = sum(1 for t in seq[-3:] if not t[1])
            # 硬锁：后续该工具调用不再执行（per-state 优先隔离并发子图；同时维护 per-thread 隔离字段）
            state.scratchpad["_stop_lock"] = tool_name
            if not state.scratchpad.get("_subgraph"):  # 子图：只写 per-state 锁，不污染主图共享字段
                self._tool_stop_locks[state.thread_id] = tool_name
            warn = (f"工具「{tool_name}」已连续失败 {fail_n} 次，已被引擎锁定禁止再调用！"
                    "本次之后你对该工具的任何调用都会被拒绝。"
                    "请换用其它工具/策略（或检查参数后换思路），若确实无法完成请直接向用户说明。")
        elif sum(1 for t in seq if t[0] == tool_name) >= 8:
            total = sum(1 for t in seq if t[0] == tool_name)
            warn = (f"「{tool_name}」累计调用已达 {total} 次。"
                    "请收敛策略：改用其他工具/方式，或直接总结现状结束任务。")
        # 完全相同 (工具+参数) 重复调用 ≥3 次 → 死循环特征，硬锁该工具（与失败锁同机制）
        # 专治『连续成功但无进展』型空转（如反复 code_exec 同样代码却写不出正确文件），
        # 既有 ASI10 只对『连续失败≥3』硬锁，此类只给软警告导致空转到步数上限。
        # 用 if not warn 包裹，不覆盖更具体的失败锁警告；仅当软警告未触发（成功型空转）时进入。
        if not warn:
            _log = state.scratchpad.get("tool_calls_log") or []
            if len(_log) >= 3:
                _last = _log[-1]
                _lk = (_last.get("name"), _last.get("args_key"))
                _same = [e for e in _log[-6:] if (e.get("name"), e.get("args_key")) == _lk]
                if len(_same) >= 3:
                    state.scratchpad["_stop_lock"] = tool_name
                    if not state.scratchpad.get("_subgraph"):  # 子图只写 per-state 锁
                        self._tool_stop_locks[state.thread_id] = tool_name
                    warn = (f"检测到对工具「{tool_name}」的完全相同参数重复调用已达 {len(_same)} 次"
                            "（疑似死循环：同样的输入却期待不同输出）。该工具已被引擎锁定禁止再调用！"
                            "请立即换用其它工具/策略，或直接向用户说明无法完成。")
        if warn:
            state.scratchpad["anomaly_warning"] = warn
        # 语义循环检测（ASI11）：识别『同工具 + 换近义词/等价改写』的重复调用——
        # 精确参数匹配只拦"完全一样"（上面），而弱模型常见"同一检索意图换 7 种说法、
        # 反复改同一文件不同措辞"（对齐 OpenHands StuckDetector / LoopGuard 的语义重复）。
        # 用字符级词袋 Jaccard 相似度（零依赖），工具相同且参数语义相近（非完全相同）→
        # 累计达 _SEM_HIT_MIN 软提示、达 _SEM_LOCK_N 硬锁该工具。
        if self._check_semantic_loop(state, tool_name, args, warn=warn):
            # 达到硬锁阈值：_check_semantic_loop 内部已置位 _stop_lock + anomaly_warning
            pass

    def _check_semantic_loop(self, state, tool_name, args, warn=""):
        """语义循环检查：同工具 + 参数语义相近（非完全相同）的重复调用 → 软提示/硬锁。

        返回 True 表示触发硬锁。以 tool_calls_log 历史记录为锚（该列表在调用本方法前已含
        当前这次），比对时剔除当前条避免『自比恒命中』；对同工具历史参数做词袋 Jaccard，
        语义相近且与当前参数不完全相同则累计，达 _SEM_HIT_MIN 软提示 / _SEM_LOCK_N 硬锁。
        """
        import re as _re

        def _tok(s):
            return frozenset(_re.findall(r"[A-Za-z]{2,}|[\u4e00-\u9fff]{2,}", (s or "").lower()))

        def _jac(a, b):
            u = a | b
            return (len(a & b) / len(u)) if u else 0.0

        _log = state.scratchpad.get("tool_calls_log") or []
        if not _log or args is None:
            return False
        cur = _log[-1]  # 当前刚完成的本次（调用点已 append）
        cur_tok = _tok(cur.get("args_key") or "")
        if not cur_tok:
            return False
        hist = [e for e in _log[-_SEM_SIM_WINDOW:] if e.get("name") == tool_name and e is not cur]
        if not hist:
            return False
        # 语义相近累计：与任一历史同工具调用的参数语义相近且不完全相同 → 计一次
        hit = False
        for e in hist:
            h = _tok(e.get("args_key") or "")
            if h and e.get("args_key") != cur.get("args_key") \
                    and _jac(cur_tok, h) >= _SEM_SIM_FLOOR:
                hit = True
                break
        if not hit:
            return False
        tot = state.scratchpad.setdefault("_sem_hits_" + tool_name, 0) + 1
        state.scratchpad["_sem_hits_" + tool_name] = tot
        if warn:
            return False  # 已有更具体的警告（失败锁/精确重复），让已有的警告生效
        if tot >= _SEM_LOCK_N:
            state.scratchpad["_stop_lock"] = tool_name
            if not state.scratchpad.get("_subgraph"):
                self._tool_stop_locks[state.thread_id] = tool_name
            state.scratchpad.setdefault(_SEM_LOCKED, []).append(tool_name)
            state.scratchpad["anomaly_warning"] = (
                f"检测到工具「{tool_name}」连续 {tot} 次参数语义相近的重复调用"
                "（换措辞但不换目的，疑似语义死循环，前几次已提示）。该工具已被引擎锁定禁止再调用！"
                "请换用其它工具/策略，或直接向用户说明无法完成。")
            return True
        if tot >= _SEM_HIT_MIN:
            state.scratchpad["anomaly_warning"] = (
                f"工具「{tool_name}」已连续 {tot} 次用语义相近的参数重复调用（换词不改目的），"
                "但仍未取得新进展。请立即收敛：基于已有结果直接下一步或换工具，"
                "不要再换措辞重试同一目的。")
        return False

    async def _parallel_subrun(self, parent_id: str, task: str, budget: int = 12) -> str:
        """U4: 并发子任务执行单元。为单个子任务构建独立子图（复用主图节点闭包，独立 SynapseState），
        跑至产出 final_output 后返回结果文本。子图禁用 HITL 挂起与流式上抛，避免卡死/污染主图。"""
        import uuid
        sub = SynapseState(
            thread_id=f"{parent_id}:sub:{uuid.uuid4().hex[:8]}",
            messages=[{"role": "user", "content": task}],
            max_steps=budget,
        )
        sub.scratchpad["_subgraph"] = True  # 子图标志：禁用 HITL 挂起 + 流式 token 上抛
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

    def _autosave_long_task(self, thread_id: str, state: SynapseState) -> None:
        """④ 长任务闭环的存档端：任务没跑完就自动落长程任务，供下一轮续跑。

        触发：本轮有计划，且（超步数截断 `_truncated` 或 计划仍有未完成步骤
        `plan_incomplete`）。已完成步数按 plan 的 done 标记统计，续跑时从剩余
        步骤接着跑，进度不再丢失。
        """
        plan = state.scratchpad.get("plan")
        if not (isinstance(plan, list) and plan):
            return
        if not (state.scratchpad.get("_truncated") or state.scratchpad.get("plan_incomplete")):
            return
        try:
            from app import tasks as _tasks

            # 步数截断时最后一步多半没产出（模型正要收尾就被掐断）；进度式打勾又可能
            # 已把它提前勾掉 → 这里把最后一步还原为未完成，保证续跑链不断。
            if state.scratchpad.get("_truncated"):
                for _s in reversed(plan):
                    if isinstance(_s, dict) and _s.get("done"):
                        _s["done"] = False
                        break
            goal = str(state.scratchpad.get("plan_origin") or "")
            if not goal:
                for m in state.messages:
                    if m.get("role") == "user" and m.get("content"):
                        goal = str(m["content"])[:200]
                        break
            summary = ""
            for m in reversed(state.messages):
                if m.get("role") == "assistant" and m.get("content"):
                    summary = str(m["content"])[:500]
                    break
            t = _tasks.save_from_plan(thread_id, goal, plan, summary)
            if t:
                print(f"[longtask:{thread_id[-8:]}] 未完结任务已存档 {t['id']} "
                      f"({t['done_steps']}/{len(t['plan'])} 步，status={t['status']})", flush=True)
        except Exception as exc:  # noqa: BLE001 - 存档失败不影响本轮回复
            print(f"[longtask] 存档异常: {type(exc).__name__}: {str(exc)[:200]}", flush=True)

    _DISTILL_PROMPT = (
        "你是记忆整理器。把零散记忆按主题合并成更少的条目："
        "只压缩改写，严禁新增或推断信息；保持原意；每条内容不超过 40 字。"
        "输出 JSON 数组（最多 5 条）："
        '[{"ids": [原编号...], "topic": "主题词", "content": "合并后内容"}]。'
        "无法归类的条目放进 topic=\"未归档\" 并保留原内容。只输出 JSON。")

    async def _distill_memories(self) -> None:
        """记忆主题归档（M5.5）：闲置 user 事实 → 主题条目（consolidate 同频）。

        只压缩不新增；preference 不参与；原条目 retract(superseded_by) 留痕；
        任何失败静默跳过——记忆原样保留，零损害。
        """
        if os.environ.get("SA_MEMORY_DISTILL", "1") != "1":
            return
        try:
            cands = self._memory.idle_user_facts(min_idle_days=14.0,
                                                 kinds=("fact",), limit=40)
        except Exception:  # noqa: BLE001
            return
        if len(cands) < 6:  # 没有足够素材就不花 token
            return
        listing = "\n".join(f"{c['id']}: {c['content'][:80]}" for c in cands)
        try:
            r = await self.router.chat(
                [{"role": "system", "content": self._DISTILL_PROMPT},
                 {"role": "user", "content": listing}],
                model=self._active_model())
            raw = (r.content or "").strip()
            m = re.search(r"\[.*\]", raw, re.S)
            merged = json.loads(m.group(0)) if m else []
        except Exception as exc:  # noqa: BLE001 - 蒸馏失败静默跳过
            logger.debug("memory distill skipped: %s", exc)
            return
        valid_ids = {c["id"] for c in cands}
        n_new = n_old = 0
        try:
            for item in merged[:5]:
                if not isinstance(item, dict):
                    continue
                src_ids = [int(i) for i in (item.get("ids") or [])
                           if int(i) in valid_ids]
                content = str(item.get("content") or "").strip()
                topic = str(item.get("topic") or "未归档").strip()[:20]
                if not content or not src_ids:
                    continue
                new_id = self._memory.add(
                    "fact", f"[{topic}] {content}"[:200],
                    importance=3, source="user")
                for sid in src_ids:
                    self._memory.retract(sid, superseded_by=new_id)
                    n_old += 1
                n_new += 1
        except Exception as exc:  # noqa: BLE001 - 半途失败不回滚（retreat 留痕可查）
            logger.debug("memory distill partial: %s", exc)
        if n_new:
            print(f"[memory-distill] 主题归档：{n_old} 条闲置事实 → {n_new} 条主题条目",
                  flush=True)
        # 归档完成后链式刷新摘要文档（MEMORY.md 层），保持注入内容不过期
        try:
            await self._regen_brief_doc()
        except Exception as exc:  # noqa: BLE001 - 摘要刷新失败不影响归档成果
            logger.debug("brief regen skipped: %s", exc)

    _BRIEF_PROMPT = (
        "你是档案管理员。把用户的长期记忆整理成一份主题化档案摘要（Markdown）。"
        "要求：① 按「项目与环境 / 偏好 / 待办」等主题分小节；"
        "② 多条零散事实合并成理解句，只压缩不新增不推断；"
        "③ 只使用给定材料里的信息；④ 全文不超过 300 字。"
        "只输出 Markdown 正文。")

    async def _regen_brief_doc(self) -> str:
        """从 user 事实蒸馏生成记忆摘要文档（MEMORY.md 层），落库并返回。"""
        facts = [mm for mm in self._memory.all()
                 if mm.get("source") == "user" and mm.get("status") == "active"]
        if not facts:
            return ""
        facts.sort(key=lambda mm: mm.get("score") or 0, reverse=True)
        listing = "\n".join(
            f"- [{mm.get('kind')}] {mm.get('content','')[:100]}"
            for mm in facts[:30])
        r = await self.router.chat(
            [{"role": "system", "content": self._BRIEF_PROMPT},
             {"role": "user", "content": listing}],
            model=self._active_model())
        doc = (r.content or "").strip().strip("`")
        if doc:
            self._memory.set_doc(doc)
            print(f"[memory-brief] 摘要已更新（{len(doc)} 字）", flush=True)
        return doc

    def _finalize(self, thread_id: str, state: SynapseState) -> Dict[str, Any]:
        """收尾：落盘 + 记忆反馈 + 情景快照 + 产物登记 + 组装结果字典。

        ⚠ 2026-09-04 事故修复：本方法曾被突触删除脚本误截断，result 字典丢失导致
        run() 返回 None → server `result.get("pending")` 抛 NoneType.get，前端先看到
        流式答案再被错误覆盖。**本方法必须返回一个 dict**（结果契约）。
        """
        self.sessions[thread_id] = state  # 保留多轮上下文（含挂起态）
        self._autosave_long_task(thread_id, state)  # 未完结任务 → 长程任务存档（可续跑）
        session_io.persist_session(self, thread_id, state)  # 落盘 SQLite（长程任务跨重启恢复）
        intr = state.scratchpad.get("_interrupt")
        # 睡眠巩固（记忆动态平衡）：每 20 次任务触发一次整理
        try:
            self._task_count = getattr(self, "_task_count", 0) + 1
            if self._task_count % 20 == 0:
                self._memory.consolidate()
                # M5.5 主题归档（后台，一次便宜 LLM 调用；失败静默零损害）
                try:
                    loop = asyncio.get_running_loop()
                    _t = loop.create_task(self._distill_memories())
                    self._bg_tasks.add(_t)
                    _t.add_done_callback(self._bg_tasks.discard)
                except RuntimeError:
                    pass
        except Exception as exc:  # noqa: BLE001
            logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
        # 记忆反馈（记忆即决策·闭环）：正常产出 +0.5 强化，挂起/无产出 -1 衰减，score<=0 自动淘汰
        mem_ids = state.scratchpad.get("used_memories") or []
        if mem_ids:
            has_reply = bool(state.final_output) or any(
                m.get("role") == "assistant" and m.get("content") for m in state.messages
            )
            delta = -1.0 if intr or not has_reply else 0.5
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
            _tools_seq = " → ".join((state.scratchpad.get("tools_used") or [])[:6]) or "无工具"
            _outcome = "完成" if state.final_output and not state.error else (
                "中断" if state.error or state.scratchpad.get("_truncated") else "无产出")
            self._memory.add_scene(thread_id, f"请求：{_last_req[:120]}｜工具：{_tools_seq}｜结果：{_outcome}")
        except Exception as exc:  # noqa: BLE001 - 情景落盘失败不影响交付
            logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
        # 产物登记：终回复中的代码块（type=code）
        try:
            _reg_code_artifacts(thread_id, state.final_output or "")
        except Exception as exc:  # noqa: BLE001 - 采集失败不影响主流程
            logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
        return {
            "reply": state.final_output,
            "tools_used": state.scratchpad.get("tools_used", []),
            "tool_calls": state.scratchpad.get("tool_calls_log", []),  # 逐次调用明细：工具调用成功率统计源
            "images": list(dict.fromkeys(state.scratchpad.get("generated_images", []))),  # 去重，前端画廊
            "thinking_logs": state.scratchpad.get("thinking_logs", []),
            "step_count": state.step_count,
            "memories_used": len(mem_ids),  # 本轮注入的记忆条数（记忆即决策·前端可见）
            # 机制徽标（前端回合 meta）：技能使用 / 引擎提醒
            "skills_used": list(dict.fromkeys(state.scratchpad.get("skills_used", []))),
            "engine_warns": state.scratchpad.get("_engine_warns", []),
            "prompts_version": _prompts_version(),  # 提示词版本进 trace（可回溯）
            # 真实 LLM A/B 指标（整轮累计，非单次）+ 缓存命中遥测
            "total_tokens": state.scratchpad.get("total_tokens", 0),
            "input_tokens": state.scratchpad.get("input_tokens", 0),
            "cache_read_tokens": state.scratchpad.get("cache_read_tokens", 0),
            "cache_creation_tokens": state.scratchpad.get("cache_creation_tokens", 0),
            "cache_hit_rate": (
                round(state.scratchpad.get("cache_read_tokens", 0) /
                      state.scratchpad["input_tokens"], 4)
                if state.scratchpad.get("input_tokens") else 0.0
            ),
            # A2A 委派转录：远程 Agent 协作对话（已结构化），前端内联展开块渲染
            "a2a_delegations": state.scratchpad.get("_a2a_delegations", []),
            # 工具 TTL 缓存命中数（本轮）：前端可见的成本优化徽标
            "tool_cache_hits": state.scratchpad.get("_tool_cache_hits", 0),
        }

    def tool_specs(self) -> List[Dict[str, Any]]:
        """已注册工具清单（供前端展示，含来源分组与激活状态）。"""
        # 当前模式下各工具是否需要人工审批（反映 hitl_mode 而非仅敏感名单）
        if self.hitl_mode == "full":
            needs = lambda _n: False
        elif self.hitl_mode == "strict":
            needs = lambda _n: True
        else:
            needs = lambda n: n in self.sensitive
        return [
            {
                "name": s.name,
                "description": s.description[:80],
                "sensitive": s.name in self.sensitive,
                "needs_approval": needs(s.name),
                "source": s.source or "local",
                "active": (
                    self.active_groups is None
                    or s.source is None
                    or s.source in self.active_groups
                ),
            }
            for s in self.registry.list_tools()
        ]

    def set_active_groups(self, groups: Optional[List[str]]) -> List[str]:
        """设置按需加载的工具组白名单（真实生效，跨会话全局）。

        None/空列表 = 全量注入；非空列表 = 仅注入这些组。返回生效后的组清单。
        """
        self.active_groups = set(groups) if groups else None
        return sorted(self.active_groups) if self.active_groups else []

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
        return self.hitl_mode

    async def add_mcp_adapter(self, adapter: "MCPToolAdapter") -> List[str]:
        """运行时动态接入一个 MCP server（子 Agent 等）：握手 + 注册其全部工具。

        返回注册的工具名列表；接入后 ``_catalog_prompt`` 自动展示新工具组。
        """
        await adapter.initialize()
        names = adapter.register_to_synapse(self.registry)
        self._adapters.append(adapter)
        return names

    async def remove_mcp_adapter(self, name: str) -> None:
        """运行时移除并关闭一个已接入的 MCP server，注销其全部工具。"""
        removed = [s.name for s in self.registry.list_tools() if s.source == name]
        for tname in removed:
            self.registry.unregister(tname)
        for i, a in enumerate(self._adapters):
            if a.name == name:
                await a.close()
                self._adapters.pop(i)
                break
        if self.active_groups and name in self.active_groups:
            self.active_groups.discard(name)
