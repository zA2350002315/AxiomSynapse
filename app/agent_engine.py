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
from collections import OrderedDict, deque
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("synapse_agent.agent_engine")

from app.models_config import configured_default_model  # 蒸馏兜底模型：用户设定的可用默认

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
from app.write_ops import (  # 写/查询判定单一真源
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
        # —— Agent 即编译器：路由前置（默认关，零行为变化）——
        # 关：所有请求走既有 loop。开：结构化请求（命中已注册程序）走编译路径，闲聊仍走 loop。
        # 运行时经 set_program_routing() 切换；默认由 SA_PROGRAM_ROUTING=1 开启。
        self.enable_program_routing = os.environ.get("SA_PROGRAM_ROUTING", "0") == "1"
        # —— 对话主链自动生产（Agent 即编译器·产线接通）——
        # 语义：enable_program_routing=True（路由未命中）且疑似可程序化任务时，现场
        # produce_and_run 编译→影子线程验证→注册进池→主线程正式跑，实现"程序自生产"。
        # 默认跟随路由开关（开路由即自产）；SA_AUTO_COMPILE=0 可单独强关（紧急闸）。
        # 判定闸 _looks_programmable 宁缺毋滥 + 每会话 _ac_max_per_thread 限次防失控。
        self.enable_auto_compile = os.environ.get("SA_AUTO_COMPILE", "1") != "0"
        self._ac_attempts: Dict[str, int] = {}     # thread_id -> 已自动生产尝试次数
        self._ac_max_per_thread = 2                # 单会话自动生产上限（防反复烧编译成本）
        self._programs: Dict[str, Any] = {}        # id -> ProgramArtifact（路由匹配用，内存态）
        self._routable_programs: set = set()       # 过验收门、可被自动路由命中的程序 id
        # 验收门（Gap 3）：默认 fail-closed——自动路由只放行过确定性验收的程序；
        # 显式 @program <id> 直呼不受限。开发期可设 SA_PROGRAM_REQUIRE_ACCEPTANCE=0 关闭。
        self._require_program_acceptance = os.environ.get(
            "SA_PROGRAM_REQUIRE_ACCEPTANCE", "1") == "1"
        self._program_run: Optional[Dict[str, Any]] = None   # 当前程序运行上下文（预算/程序id）
        self._in_program_run: bool = False         # 防 _run_impl 路由递归
        self._baseline_pid: Optional[str] = None   # run_baseline 期间临时标记，供 ledger 打 "loop:<pid>"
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
        # 命令熔断滑动窗口（per-thread → action → deque）：**运行时瞬态，不入 state**——
        # deque 无法被 pydantic 序列化，曾存 scratchpad 致 checkpoint save 崩
        # （PydanticSerializationError: collections.deque）；与 _tool_stop_locks 同构归实例。
        self._cmd_fail_windows: Dict[str, Dict[str, deque]] = {}
        # 工具结果短 TTL 缓存：同工具+同参数的只读调用在 TTL 内直接回缓存（砍重复回读空转轮）。
        # TTL 默认 30s（SA_TOOL_CACHE_TTL 覆盖，0=关闭）；缓存逻辑在 graph_runtime.tool_node。
        # LRU 工具缓存（2026-09-02 审计修复：原为"满 400 一把梭 clear"——命中率脉冲式
        # 归零；改 OrderedDict 淘汰最旧 + 命中挪尾，容量内持续保温）
        self._tool_cache: "OrderedDict[str, Any]" = OrderedDict()  # {key: (expire_ts, ToolResult)}
        self._tool_cache_ttl = float(os.environ.get("SA_TOOL_CACHE_TTL", "30"))
        # 长期记忆（记忆即决策）：Agent 主动 remember() 写入，检索注入，反馈分驱动遗忘
        self._memory = memory if memory is not None else MemoryStore(memory_path or "memory.db")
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
        self._start_lock = asyncio.Lock()  # start() 并发防抖（多线程 HTTP server 下防重复注册）
        # 会话级并发锁：同一 thread_id 的 run/resume 串行化（多线程 HTTP server 下并发请求竞态防护）
        self._thread_locks: Dict[str, asyncio.Lock] = {}
        # 程序物化/运行锁（实例级）：_exec_program 会改写 _in_program_run /
        # _program_run / graph_spec 并重建 self.app，而上方的会话锁是 per-thread
        # 的——不同会话并发跑不同程序时会交错踩踏（A 物化的图被 B 重建）。默认
        # loop 不触碰这些状态，不受本锁影响。
        # 锁序：thread_lock → program_lock。_exec_program 内部只调用 lock-free 的
        # _run_impl，不会反向获取 thread_lock；且 _run_impl 的路由分支有
        # `not self._in_program_run` 防递归，故不存在重入死锁。
        self._program_lock = asyncio.Lock()
        self.app: Optional[SynapseGraph] = None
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
        self._bg_max = int(os.environ.get("SA_MAX_BG_TASKS", "16") or 16)  # 后台任务并发上限
        self._bg_timeout = float(os.environ.get("SA_BG_TIMEOUT", "90") or 90)  # 单个后台任务超时（秒）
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

    # ---------- 状态回滚（用户反悔类场景，2026-09-04）----------

    def list_rollback_points(self, thread_id: str) -> List[dict]:
        """列出某 thread 可用的回退点（按节点执行先后，index 自增）。

        每个回退点 = 该节点执行结束后的完整状态快照元信息（不含 state 本体，避免大对象传输）。
        """
        hist = self._rollback_history.get(thread_id) or []
        return [
            {"index": i, "node": e["node"], "step_count": e["step_count"],
             "ts": e["ts"], "preview": e["preview"]}
            for i, e in enumerate(hist)
        ]

    async def rollback_thread(self, thread_id: str, index: int) -> dict:
        """回退到指定 index 的快照：还原该节点结束时的完整状态，并截断其后历史。

        还原后状态写回 SQLite saver，下一轮 /api/chat 的 restore_session 即加载回退点，
        实现「用户反悔 / 撤回到上一节点」语义。返回回退后的回退点元信息。
        """
        hist = self._rollback_history.get(thread_id)
        if not hist:
            raise SynapseError(f"thread '{thread_id}' 暂无回退点（需先跑过至少一个节点）")
        if index < 0 or index >= len(hist):
            raise SynapseError(f"index 越界：合法范围 0~{len(hist) - 1}，收到 {index}")
        snap = hist[index]["state"].model_copy(deep=True)
        # 写回持久 checkpoint：下一轮恢复即落到该回退点（in-memory _step_saver 由 run 期间重写，无需动）。
        await self.saver.save(thread_id, snap)
        # 截断尾部：回退点之后的历史已失效
        self._rollback_history[thread_id] = hist[:index + 1]
        e = hist[index]
        # 清掉内存里的旧活动会话，强制下一轮从 saver 重新加载回退点
        self.sessions.pop(thread_id, None)
        return {
            "rolled_back_to": index,
            "node": e["node"],
            "step_count": e["step_count"],
            "ts": e["ts"],
            "preview": e["preview"],
            "remaining_points": len(self._rollback_history[thread_id]),
        }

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

    # 2026-09-06 路径乙：lite/full 档位机制整体移除——全量 schema 瘦身（synapse_agent/tools.py
    # _slim_json_schema：108k 字符 → ~30k）后每轮恒注入全量，档位降级已无存在价值。
    # 历史动机（闲聊轮省 ~25k token）被瘦身替代；档位带来的「对话中段任务请求锁死 lite」
    # 结构盲区（thread tmtounjmd 实证）随删除一并根治。

    def _build_tools(self, thread_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """本轮注入的工具列表：激活组完整 Schema + enable_tool_group 元工具。

        恒注入全量（schema 已在出口瘦身，~8k token/轮）。重工具（SLOW_TOOL_HINT）
        默认剔除——模型看不到就不会误调，杜绝大目录递归扫描卡死会话。
        未设 active_groups 时挂 enable_tool_group 元工具，模型按需自激活扩展组。
        """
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

    _THREAD_LOCKS_MAX = 512

    def _lock_for(self, thread_id: str) -> asyncio.Lock:
        """获取 thread 级并发锁（同一会话的 run/resume 串行化，防多线程 HTTP server 竞态）。

        锁按 thread_id 缓存，长跑服务会累积海量 thread_id —— 只增不减即内存泄漏。
        故设上限：超限时回收**当前未被持有**的锁（已释放的锁不存在等待者，回收
        安全；正在跑的会话锁不动）。极端情况下若全部被占用则记日志并跳过淘汰，
        宁可短暂超限也不破坏互斥语义。
        """
        lock = self._thread_locks.get(thread_id)
        if lock is None:
            if len(self._thread_locks) >= self._THREAD_LOCKS_MAX:
                for key in [k for k, v in self._thread_locks.items() if not v.locked()]:
                    self._thread_locks.pop(key, None)
                if len(self._thread_locks) >= self._THREAD_LOCKS_MAX:
                    logger.warning(
                        "[agent] _thread_locks 达上限 %d 且全部被占用，跳过本次淘汰",
                        self._THREAD_LOCKS_MAX)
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
        on_reasoning: Optional[Callable[[str], None]] = None,
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        """处理一轮用户消息。返回 {reply} / {pending} / {error}。

        会话级并发锁：同一 thread_id 的并发请求排队执行（防 state 竞态/实例变量互踩）。
        """
        async with self._lock_for(thread_id):
            return await self._run_impl(
                thread_id, user_message, stream=stream,
                on_token=on_token, on_reasoning=on_reasoning, model=model,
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
    ) -> Dict[str, Any]:
        """处理一轮用户消息。返回 {reply} / {pending} / {error}。

        ``stream=True`` 时 LLM 增量经 ``on_token``（content，同步回调，工作线程执行）
        与 ``on_reasoning``（思考通道）实时上抛——只上抛最终回答轮的文本增量，
        工具调用轮不流式。空串语义：content 通道 = 轮次重置、reasoning 通道 = 思考段重置。
        """
        if self.app is None:
            return {"error": "引擎未初始化（start() 未调用）"}
        state = self.sessions.get(thread_id)
        if state is None:
            # 从持久化恢复（长程任务：重启后消息历史/挂起态仍在）
            state = await session_io.restore_session(self, thread_id)
        elif state.scratchpad.get(INTERRUPT_KEY):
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
            # （_in_program_run → program_id；_baseline_pid → loop:pid）。若上一轮是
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
        ):
            state.scratchpad.pop(_turn_key, None)
        # 动态前缀清理：_sem_hits_<tool> 是语义锁累计计数（键名含工具名无法在显式
        # 清单列全）。跨 run 不清 → 上轮任务计数残留会把新任务推到锁阈值（例：任务 A
        # 累计 4 次未锁，任务 B 同 thread 再调该工具 1 次即 tot=5 误锁）。与 _tool_seq
        # 同为检测输入，每 run 归零。列表推导复制键集避免遍历中改 dict。
        for _sk in [k for k in state.scratchpad if k.startswith("_sem_hits_")]:
            state.scratchpad.pop(_sk, None)
        # Agent 即编译器：把本次运行的「程序身份」打进 scratchpad，供 ledger 按
        # program_id 归因（SynapseState 无 meta 字段，主路径靠 scratchpad）。
        # baseline 运行（默认 loop 跑同任务）打 "loop:<pid>" 标签，作摊销真分母。
        if self._in_program_run and self._program_run:
            state.scratchpad["_program_id"] = self._program_run["program_id"]
        elif getattr(self, "_baseline_pid", None):
            state.scratchpad["_program_id"] = "loop:" + self._baseline_pid
        try:
            # 历史摘要压缩：裁剪掉早期对话时，用一次 LLM 调用把要点提炼成摘要，
            # 后续轮注入——省 token 同时不丢早期信息（目标/路径/结论/未完成项）
            if dropped:
                try:
                    await session_io.compress_history(self, state, dropped)
                except Exception as exc:  # noqa: BLE001 - 压缩失败不影响主流程
                    logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
            # 路由前置（Agent 即编译器）：仅开启 + 未在程序运行中（防递归）+ 命中已注册程序时，
            # 接管流量走编译路径；否则维持默认 loop。默认关闭 → 零行为变化。
            # scene_hint=dialogue 整段豁免（自动路由 + 自动编译）：闲聊场景零程序化——
            # keywords（"报告"/"数据库"）与判定闸词表在对话里都是高频误触源；
            # 显式 @program 直呼在消息解析层、不受此影响。
            if (self.enable_program_routing and not self._in_program_run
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
            try:
                from app.memory_store import capture_user_directive
                _cap = capture_user_directive(user_message)
                if _cap:
                    self._memory.add("preference", _cap, importance=4,
                                     source="user", evidence=_cap)
                    print(f"[memory:{thread_id[-8:]}] 捕获用户指令/偏好（source=user）：{_cap[:60]}", flush=True)
            except Exception as exc:  # noqa: BLE001 - 捕获失败不影响主流程
                logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
            # 程序运行期预算注入（仅 _exec_program 设置 self._program_run 时生效；默认 loop 为 None）。
            # max_steps 直接收紧 state.max_steps；max_tokens/deadline_s 经 _program_budget 交给
            # llm_node 包裹护栏（route_llm 见 _budget_hit 收尾）。
            _pr = self._program_run
            if _pr:
                state.scratchpad["_program_id"] = _pr["program_id"]
                _b = _pr["budget"]
                if _b.get("max_steps"):
                    state.max_steps = min(state.max_steps, int(_b["max_steps"]))
                if _b.get("max_tokens") or _b.get("deadline_s"):
                    state.scratchpad["_program_budget"] = {
                        "max_tokens": int(_b.get("max_tokens", 0) or 0),
                        "deadline_s": int(_b.get("deadline_s", 0) or 0),
                    }
                if _b.get("deadline_s"):
                    state.scratchpad["_program_deadline"] = time.monotonic() + int(_b["deadline_s"])
            final = await self.app.run(state)
            return self._finalize(thread_id, final)
        except asyncio.CancelledError:
            # 用户点击"停止"：当前节点可能已生成 assistant(tool_calls) 但还没执行 tool_node。
            # 若不清理，残留消息下次请求会触发 LLM 400。清理后落盘，再向上传播取消信号。
            session_io.sanitize_messages(state)
            state.scratchpad.pop(TOOL_CALL_KEY, None)
            state.scratchpad.pop("tool_calls", None)
            state.scratchpad.pop(NODE_DETAIL_KEY, None)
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
            # ContextVar 全部复位（此前只复位 model——thread/stream 残留会
            # 泄漏到同一 task 的后续代码）
            self._run_model_ctx.set(None)
            self._stream_cb_ctx.set(None)
            self._reasoning_cb_ctx.set(None)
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
                       args: Optional[dict] = None, at: Optional[int] = None) -> None:
        """异常序列硬锁检测（ASI10 防失控循环）。

        软提示注入通道已于 2026-09-03 整体移除（用户拍板"引擎提醒画蛇添足"），
        本方法只保留止损硬锁副作用：同一工具连续失败 ≥3 或完全相同参数重复 ≥3
        → _stop_lock 锁定该工具，后续调用由 route_tool 拒绝执行（秒返不空转）。

        at=log 下标：被检条目在 tool_calls_log 中的位置（2026-09-06 审查新增锚点
        显式化）。tool_node 的 _run_anomaly_locks 对并行 merge 后本轮新增的每条逐一
        检测时传入，避免非末条拿 _log[-1]（别的调用）做同参/语义锚而错位。单测/直调
        不传 → 回落 _log[-1]（兼容既有调用约定）。
        """
        seq = state.scratchpad.setdefault("_tool_seq", [])
        seq.append((tool_name, ok))
        # 同一工具连续失败 ≥3 次 → 引擎硬锁（下次调用直接拒绝执行）
        if not ok and len(seq) >= 3 and all(t[0] == tool_name and not t[1] for t in seq[-3:]):
            # 硬锁：后续该工具调用不再执行（per-state 优先隔离并发子图；同时维护 per-thread 隔离字段）
            state.scratchpad["_stop_lock"] = tool_name
            if not state.scratchpad.get("_subgraph"):  # 子图：只写 per-state 锁，不污染主图共享字段
                self._tool_stop_locks[state.thread_id] = tool_name
        # 完全相同 (工具+参数) 重复调用 ≥3 次 → 死循环特征，硬锁该工具（与失败锁同机制）
        # 专治『连续成功但无进展』型空转（如反复 code_exec 同样代码却写不出正确文件），
        # 既有 ASI10 只对『连续失败≥3』硬锁，此类若只软提示会空转到步数上限（09-03
        # 软提示通道移除后由硬锁直接补位，见 graph_runtime 拒绝执行）。
        else:
            _log = state.scratchpad.get("tool_calls_log") or []
            if len(_log) >= 3:
                _last = _log[at] if at is not None else _log[-1]
                _lk = (_last.get("name"), _last.get("args_key"))
                _same = [e for e in _log[-6:] if (e.get("name"), e.get("args_key")) == _lk]
                if len(_same) >= 3:
                    state.scratchpad["_stop_lock"] = tool_name
                    if not state.scratchpad.get("_subgraph"):  # 子图只写 per-state 锁
                        self._tool_stop_locks[state.thread_id] = tool_name
        # 语义循环检测（ASI11）：识别『同工具 + 换近义词/等价改写』的重复调用——
        # 精确参数匹配只拦"完全一样"（上面），而弱模型常见"同一检索意图换 7 种说法、
        # 反复改同一文件不同措辞"（对齐 OpenHands StuckDetector / LoopGuard 的语义重复）。
        # 用字符级词袋 Jaccard 相似度（零依赖），工具相同且参数语义相近（非完全相同）→
        # 累计达 _SEM_LOCK_N 硬锁该工具（软提示档随 09-03 通道移除）。
        self._check_semantic_loop(state, tool_name, args, at=at)

    def _check_semantic_loop(self, state, tool_name, args, at: Optional[int] = None):
        """语义循环硬锁：同工具 + 参数语义相近（非完全相同）的重复调用 → 硬锁。

        返回 True 表示触发硬锁。以 tool_calls_log 历史记录为锚（该列表在调用本方法前已含
        当前这次；at 为被检条目的 log 下标，None 回落 _log[-1]），比对时剔除当前条避免
        『自比恒命中』；对同工具历史参数做词袋 Jaccard，累计达 _SEM_LOCK_N 即锁定该工具
        （_SEM_HIT_MIN 软提示档随 09-03 软提示通道移除，无中间反馈，直接累计到硬锁阈值）。
        已有硬锁（失败/精确重复止损锁）时让位——_stop_lock 为单值语义，避免顶掉更具体
        的止损锁。
        """
        import re as _re

        def _tok(s):
            return frozenset(_re.findall(r"[A-Za-z]{2,}|[\u4e00-\u9fff]{2,}", (s or "").lower()))

        def _jac(a, b):
            u = a | b
            return (len(a & b) / len(u)) if u else 0.0

        # 已有硬锁（失败止损/精确重复）优先，让位不覆盖
        if state.scratchpad.get("_stop_lock") or self._tool_stop_locks.get(state.thread_id):
            return False
        _log = state.scratchpad.get("tool_calls_log") or []
        if not _log or args is None:
            return False
        cur = _log[at] if at is not None else _log[-1]  # 被检条目（当前刚完成的本次）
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
        if tot >= _SEM_LOCK_N:
            state.scratchpad["_stop_lock"] = tool_name
            if not state.scratchpad.get("_subgraph"):
                self._tool_stop_locks[state.thread_id] = tool_name
            return True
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

    # 会话提炼（P0，2026-09-05）：当轮用户消息含持久断言信号才值得花一次 cheap LLM。
    # 闸是宽信号（宁多勿漏）——提炼 prompt 自带"宁缺毋滥 + quote 可溯源"纪律兜底，
    # 断言类直入 user 事实，推断类走 note_candidate（同内容 2 次才转正，防自证污染）。
    _CONV_DISTILL_TRIGGER = re.compile(
        r"(我在|我是|我用|我有|我们|我的|项目|仓库|代码库|技术栈|框架|平台|环境|"
        r"住在|喜欢|习惯|偏好|不喜欢|讨厌|需要|不需要|不用|别|不要|以后|正在|"
        r"最近|已经|打算|换到|切到|迁移|部署|开发|上线|记得|我的电脑|这台机器)", re.S)
    _CONV_DISTILL_PROMPT = (
        "你是记忆提炼器。从一段对话中抽取值得长期记住的用户信息，最多 2 条。\n"
        "规则：\n"
        "① 只提炼用户陈述的持久信息（身份/环境/项目/使用习惯/风格偏好/决策）；\n"
        "② 当轮一次性任务请求（帮我查/给我写/把 X 做成 Y）不是记忆，禁止提炼；\n"
        "③ 禁止把 AI 回复内容、工具执行结果或注入的系统上下文当作记忆；禁止推断未明说内容；\n"
        "④ content 不超过 60 字，须直接可追溯到用户原话；\n"
        "⑤ 宁缺毋滥：无把握返回空数组。\n"
        "输出 JSON 数组："
        '[{"kind":"fact|preference","content":"…","asserted":true,"quote":"用户原话片段"}]。\n'
        "asserted=true 仅当该信息是用户明确断言（quote 必须能在用户消息原文中找到）；"
        "基于对话的合理推断则 asserted=false。只输出 JSON。")

    _DISTILL_PROMPT = (
        "你是记忆整理器。把零散记忆按主题合并成更少的条目："
        "只压缩改写，严禁新增或推断信息；保持原意；每条内容不超过 40 字。"
        "输出 JSON 数组（最多 5 条）："
        '[{"ids": [原编号...], "topic": "主题词", "content": "合并后内容"}]。'
        "无法归类的条目放进 topic=\"未归档\" 并保留原内容。只输出 JSON。")

    async def _maybe_distill_conversation(self, thread_id: str, user_text: str,
                                          reply: str) -> None:
        """会话提炼（P0 记忆漏斗·治"记不住"）：收尾后台抽 0~2 条事实/偏好。

        触发闸：信号正则命中（宽，宁多勿漏）+ 同线程 300s 节流（防每轮都烧 token）；
        提炼 prompt 自带宁缺毋滥 + quote 可溯源约束，不中即空数组零落库。

        落库分流（信任阶梯不破）：
        - asserted=true 且 quote 可在用户原文找到 → add(source=user, evidence=quote)
          直入 active——这是用户亲口断言，与 capture_user_directive 同级可信；
        - quote 校验不过（模型声称断言但原话对不上）→ 降级 note_candidate 防幻觉；
        - asserted=false（模型推断）→ note_candidate，同内容 2 次出现自动转正。
        任何失败静默——后台任务，提炼失败绝不影响主流程。
        """
        if os.environ.get("SA_MEM_CONV_DISTILL", "1") != "1":
            return
        text = (user_text or "").strip()
        if len(text) < 8 or not self._CONV_DISTILL_TRIGGER.search(text):
            return
        ts = getattr(self, "_distill_ts", None)
        if ts is None:
            ts = self._distill_ts = {}
        now = time.time()
        if now - ts.get(thread_id, 0.0) < 300.0:  # 同线程 5 分钟内不重复提炼
            return
        ts[thread_id] = now
        material = (f"用户消息：{text[:600]}\n"
                    f"AI 回复：{(reply or '').strip()[:400]}")
        try:
            r = await self.router.chat(
                [{"role": "system", "content": self._CONV_DISTILL_PROMPT},
                 {"role": "user", "content": material}],
                model=self._active_model() or configured_default_model())
            raw = (r.content or "").strip()
            m = re.search(r"\[.*\]", raw, re.S)
            items = json.loads(m.group(0)) if m else []
        except Exception as exc:  # noqa: BLE001 - 提炼失败静默（后台零损害）
            logger.debug("conv distill skipped: %s", exc)
            return
        added = cand = 0
        for it in (items or [])[:2]:
            if not isinstance(it, dict):
                continue
            kind = str(it.get("kind") or "")
            if kind not in ("fact", "preference"):
                continue
            content = str(it.get("content") or "").strip()[:80]
            quote = str(it.get("quote") or "").strip()[:200]
            if not content:
                continue
            asserted = bool(it.get("asserted"))
            # quote 校验：声称 user 断言但原话在用户消息里找不到 → 降级推断（防幻觉造假）
            if asserted and quote and quote[:24] not in text:
                asserted = False
            try:
                if asserted:
                    self._memory.add(kind, content, importance=3, source="user",
                                     evidence=quote or text[:120])
                    added += 1
                else:
                    self._memory.note_candidate(kind, content, importance=3,
                                                evidence=quote or text[:120])
                    cand += 1
            except Exception as exc:  # noqa: BLE001 - 单条落库失败不影响其余
                logger.debug("conv distill store: %s", exc)
        if added or cand:
            print(f"[conv-distill:{thread_id[-8:]}] 提炼 {added} 条直入 + {cand} 条候选",
                  flush=True)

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
                model=self._active_model() or configured_default_model())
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
        """从 user 事实蒸馏生成记忆摘要文档（MEMORY.md 层），落库并返回。

        修复（2026-09-05）：蒸馏按钮在非聊天上下文触发时 `_active_model()` 为 None，
        会回落到 router 默认模型（= models.json 首个注册模型 `deepseek/deepseek-v4-flash`，
        该 key 余额不足 402），LLM 调用抛错被 `run_coroutine_threadsafe` 静默吞掉、
        摘要永远空白。现显式回落到 `configured_default_model()`（用户设定的可用默认模型）。
        LLM 失败则向上抛，由 api_system 的 done_callback 记录，不本地兜底。
        """
        facts = [mm for mm in self._memory.all()
                 if mm.get("source") == "user" and mm.get("status") == "active"]
        if not facts:
            return ""
        facts.sort(key=lambda mm: mm.get("score") or 0, reverse=True)
        listing = "\n".join(
            f"- [{mm.get('kind')}] {mm.get('content','')[:100]}"
            for mm in facts[:30])
        model = self._active_model() or configured_default_model()
        r = await self.router.chat(
            [{"role": "system", "content": self._BRIEF_PROMPT},
             {"role": "user", "content": listing}],
            model=model)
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
        intr = state.scratchpad.get(INTERRUPT_KEY)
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
        # 会话提炼（P0 记忆漏斗）：后台 cheap LLM 抽 0~2 条事实/偏好——用户断言直入
        # user 事实、推断走候选，节流+信号闸控成本，失败零损害（绝不阻塞返回）。
        try:
            _loop = asyncio.get_running_loop()
            _t = _loop.create_task(self._maybe_distill_conversation(
                thread_id, _last_req or "", state.final_output or ""))
            self._bg_tasks.add(_t)
            _t.add_done_callback(self._bg_tasks.discard)
        except RuntimeError:
            pass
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
            _took = " → ".join((state.scratchpad.get("tools_used") or [])[:6]) or "无"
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
            "engine_warns": state.scratchpad.get(ENGINE_WARNS_KEY, []),
            "plan": [dict(p) for p in (state.scratchpad.get("plan") or [])],  # T5 计划卡片数据源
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

    # ============ Agent 即编译器：路由前置 ============
    # 设计：结构化请求 → 命中已注册程序 → 物化程序拓扑并运行（build_graph 已修
    # clobber，程序拓扑真正生效）→ 运行后还原默认图，保证后续 chit-chat 正常。
    # 默认 enable_program_routing=True → 未命中已注册程序时仍走既有 loop，零行为变化；
    # 仅命中（关键词/正则/@program 指令）才接管走编译路径（宁缺毋滥）。

    def set_program_routing(self, on: bool) -> bool:
        """运行时切换路由前置（即时生效，无需重启）。"""
        self.enable_program_routing = bool(on)
        return self.enable_program_routing

    def register_program(self, source, *, verified_ok: bool = False,
                         persist: bool = True) -> str:
        """注册一个程序（供路由匹配）。source 可为：
        - dict：工件 JSON
        - str/Path：工件 JSON 文件路径
        - ProgramArtifact 实例
        返回程序 id。同时落 ProgramRegistry 状态（best-effort）。

        ``verified_ok=True``（自动生产通道）：程序经 produce_and_run **运行期真跑验证**
        通过——这是「已验证的执行」而非模型自述，与验收门同向（fail-closed 防的是
        「没验证过的坏程序」毒回路）。真跑验证过的 llm 产程序直接视为轻量验收等价物，
        允许进自动路由池自我复用；无此标记仍走确定性验收门（fail-closed）。

        持久化：dict / ProgramArtifact 来源注册成功后落盘 ``programs/<id>.json``
        （重启 scan 恢复的持久层）；str/Path 来源本身已在盘，不重复写。
        ``verified_ok`` 通道会把 run_verified 固化进工件 provenance——重启后 scan
        恢复读回该标记仍可进路由池（无 acceptance.tests 的 llm 产物不因此失去复用资格）。
        """
        from app.program.runner import ProgramRegistry, ProgramRunner
        from app.program.schema import ProgramArtifact
        _from_file = False
        if isinstance(source, ProgramArtifact):
            art = source
        elif isinstance(source, dict):
            art = ProgramArtifact.model_validate(source)
        elif isinstance(source, (str, Path)):
            art = ProgramRunner.load(source).artifact
            _from_file = True
        else:
            raise TypeError(f"不支持的 program source 类型：{type(source)}")
        if verified_ok:
            # 运行期真跑验证是「发生过的事实」，固化进工件持久层供重启后重放判断
            art.provenance.run_verified = True
        self._programs[art.id] = art
        # —— 验收门（Gap 3）：自动路由只放行「过确定性验收」的程序——无测试声明或
        # 验收未过一律仅登记不路由（fail-closed，毒回路防护通电）。信号源是测试通过
        # 与否，不是模型自述（与已砍的 distill 回流相反）。显式 @program <id> 直呼
        # 不受限（用户明确意图，且运行失败有 recompile 自愈兜底）。
        if self._require_program_acceptance:
            if verified_ok or art.provenance.run_verified:
                # 自动生产通道（或重启后重放其持久标记）：运行期真跑已验证，轻量验收等价物
                _ok = True
            elif art.acceptance.tests:
                try:
                    _rep = ProgramRunner(art).accept()
                    _ok = bool(_rep.get("passed"))
                except Exception as exc:  # noqa: BLE001 - 验收执行异常按未过处理
                    logger.warning("[program] %s 验收执行异常: %s", art.id, exc)
                    _ok = False
            else:
                _ok = False
            if _ok:
                self._routable_programs.add(art.id)
            else:
                self._routable_programs.discard(art.id)
                logger.warning(
                    "[program] %s 未过验收门（无测试或未通过），仅登记不参与自动路由", art.id)
            try:
                ProgramRegistry().register(art, acceptance_passed=1 if _ok else 0)
            except Exception as exc:  # noqa: BLE001 - 状态库不可用时不影响内存路由
                logger.debug("[program] register db skip: %s", exc)
        else:
            self._routable_programs.add(art.id)
            try:
                ProgramRegistry().register(art)
            except Exception as exc:  # noqa: BLE001 - 状态库不可用时不影响内存路由
                logger.debug("[program] register db skip: %s", exc)
        # —— 持久化：非文件来源落盘（重启恢复的持久层）；失败不阻断注册
        if persist and not _from_file:
            try:
                self._persist_artifact(art)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[program] %s 落盘失败: %s", art.id, exc)
        # —— 同步登记处「已下线」状态到路由池（用户曾 deprecate 的重注册后仍不自动路由）
        self._apply_registry_deprecations()
        print(f"[program] 已注册程序 {art.id}（v{art.version}，节点 {len(art.nodes)}）", flush=True)
        return art.id

    def scan_programs_dir(self, directory: Optional[Union[str, Path]] = None) -> int:
        """启动时扫描程序目录并逐个注册（重启不丢注册表：count 不再归零）。

        默认 ``<仓库根>/programs``；可用 ``SA_PROGRAMS_DIR`` 覆盖。验收门照跑
        （每个工件走 register_program 的 fail-closed 语义：无测试/未过仅登记不路由），
        单文件损坏/验收异常跳过并告警，不阻断其余程序与引擎启动。
        扫描完成后同步登记处「已下线」状态（DB status=deprecated 的不进自动路由池）。
        """
        base = Path(directory or os.environ.get("SA_PROGRAMS_DIR")
                    or self._programs_dir())
        if not base.is_dir():
            print(f"[program] 程序目录不存在，跳过扫描: {base}", flush=True)
            return 0
        n = 0
        for p in sorted(base.glob("*.json")):
            try:
                self.register_program(p)
                n += 1
            except Exception as exc:  # noqa: BLE001 - 单工件失败不阻断启动
                print(f"[program] 启动注册失败（跳过）: {p.name} → {type(exc).__name__}: {exc}",
                      flush=True)
        if n:
            print(f"[program] 启动扫描注册 {n} 个程序（共 {len(self._programs)} 在册）", flush=True)
        return n

    # ---------- 程序管理（持久化 / 删除 / 下线恢复 / 编辑触发词） ----------

    def _programs_dir(self) -> Path:
        """程序工件持久层目录（落盘 / 启动扫描共用同一基准）。"""
        return Path(os.environ.get("SA_PROGRAMS_DIR")
                    or (Path(__file__).resolve().parents[1] / "programs"))

    def _persist_artifact(self, art) -> Path:
        """把工件写盘为 ``programs/<id>.json``（幂等覆盖，重启恢复的持久层）。"""
        d = self._programs_dir()
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{art.id}.json"
        p.write_text(art.model_dump_json(indent=2), encoding="utf-8")
        return p

    def _artifact_on_disk(self, pid: str) -> Optional[Path]:
        p = self._programs_dir() / f"{pid}.json"
        return p if p.is_file() else None

    def _apply_registry_deprecations(self) -> None:
        """把登记处 DB 里已下线（status=deprecated）的程序移出自动路由池。

        重启 scan 恢复后调用：保证用户曾「下线」的程序不因重新注册而复活路由。
        """
        try:
            from app.program.runner import ProgramRegistry
            rows = ProgramRegistry().list()
            for r in rows:
                if r.get("status") == "deprecated" and r.get("id") in self._routable_programs:
                    self._routable_programs.discard(r["id"])
        except Exception as exc:  # noqa: BLE001 - 状态库不可用不影响路由
            logger.debug("[program] deprecations sync skip: %s", exc)

    def unregister_program(self, pid: str) -> Dict[str, Any]:
        """彻底删除一个程序：内存注册表 + DB 登记处 + 磁盘工件文件三清。"""
        existed = pid in self._programs or pid in self._routable_programs
        self._programs.pop(pid, None)
        self._routable_programs.discard(pid)
        try:
            from app.program.runner import ProgramRegistry
            ProgramRegistry().delete(pid)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[program] registry delete skip: %s", exc)
        removed_file = None
        try:
            fp = self._artifact_on_disk(pid)
            if fp:
                fp.unlink()
                removed_file = str(fp)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[program] %s 工件文件删除失败: %s", pid, exc)
        if not existed:
            return {"ok": False, "error": f"程序 {pid} 未在册"}
        print(f"[program] 已删除程序 {pid}（文件: {removed_file or '无'}）", flush=True)
        return {"ok": True, "id": pid, "removed_file": removed_file}

    def set_program_enabled(self, pid: str, enabled: bool) -> Dict[str, Any]:
        """下线/恢复单个程序：控制是否参与自动路由（注册保留，@program 显式直呼不受限）。

        - 下线：移出自动路由池 + DB 置 deprecated（重启后由 register 的状态保留语义
          + _apply_registry_deprecations 继续保持下线）。
        - 恢复：若过验收门（或 run_verified）重新进池 + DB 置 active。
        """
        art = self._programs.get(pid)
        if art is None:
            return {"ok": False, "error": f"程序 {pid} 未在册"}
        try:
            from app.program.runner import ProgramRegistry
            reg = ProgramRegistry()
        except Exception as exc:  # noqa: BLE001
            reg = None
        if enabled:
            ok = False
            if not self._require_program_acceptance:
                ok = True
            elif art.provenance.run_verified or art.acceptance.tests:
                ok = True  # 曾过验收 / 曾真跑验证的，恢复即放行（与 register 判定同向）
            if ok:
                self._routable_programs.add(pid)
            else:
                return {"ok": False, "error": f"程序 {pid} 未过验收门，无法恢复自动路由（可 @program 显式调用）"}
            if reg:
                reg.promote(pid, art.version)
            note = "已恢复自动路由"
        else:
            self._routable_programs.discard(pid)
            if reg:
                reg.deprecate(pid, art.version)
            note = "已下线（保留注册，仅不再自动路由；@program 显式直呼仍可用）"
        return {"ok": True, "id": pid, "routed": pid in self._routable_programs, "note": note}

    def update_program_match(self, pid: str, *, keywords: Optional[List[str]] = None,
                             regex: Optional[str] = None) -> Dict[str, Any]:
        """编辑程序的路由触发词（keywords 全空 + regex 为空 = 取消自动路由资格，仅 @program）。

        改完写回内存工件并落盘，路由池归属按「是否有任何触发规则」同步。
        """
        art = self._programs.get(pid)
        if art is None:
            return {"ok": False, "error": f"程序 {pid} 未在册"}
        from app.program.schema import ProgramMatch
        cur = art.match
        new_kw = list(keywords) if keywords is not None else (list(cur.keywords) if cur else [])
        new_rx = regex if regex is not None else (cur.regex if cur else None)
        # 触发词全部清空 + 无正则 → 取消 match（仅 @program 可触发）
        if not new_kw and not new_rx:
            art.match = None
        else:
            art.match = ProgramMatch(keywords=new_kw, regex=new_rx,
                                     priority=cur.priority if cur else 0)
        # —— 重新判定路由资格（与 register_program 同款，避免双写判定）——
        if self._require_program_acceptance:
            # 有触发规则 + 曾过验收/真跑验证 才保留自动路由资格
            _ok = bool(art.match is not None and (art.provenance.run_verified or art.acceptance.tests))
            if _ok:
                self._routable_programs.add(pid)
            else:
                self._routable_programs.discard(pid)
        else:
            self._routable_programs.add(pid)
        try:
            self._persist_artifact(art)
            saved = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("[program] %s match 更新落盘失败: %s", pid, exc)
            saved = False
        return {"ok": True, "id": pid, "match_keywords": (art.match.keywords if art.match else []),
                "match_regex": (art.match.regex if art.match else None),
                "routed": pid in self._routable_programs, "saved": saved}

    def list_programs(self) -> List[Dict[str, Any]]:
        """列出已注册程序（含路由命中规则摘要）。"""
        out = []
        for art in self._programs.values():
            m = art.match
            out.append({
                "id": art.id, "version": art.version, "nodes": len(art.nodes),
                "match_keywords": (m.keywords if m else []),
                "match_regex": (m.regex if m else None),
                "has_acceptance": bool(art.acceptance.tests),
                "run_verified": bool(art.provenance.run_verified),
                "routed": art.id in self._routable_programs,
                "persisted": self._artifact_on_disk(art.id) is not None,
                # 基线任务文案（供前端跑默认 loop 基线 / 展示卡片用）：
                # 优先取 task.description，回落 provenance.source_task（作者化原话）。
                # 此前前端硬编码「记忆体检」——注册第二个程序后基线会跑错任务。
                "task_description": (
                    (art.task or {}).get("description")
                    or art.provenance.source_task
                    or ""),
            })
        return out

    def _load_program_artifact(self, pid: str):
        return self._programs.get(pid)

    def _route_program(self, message: str) -> Optional[str]:
        """路由决策（纯启发，无 LLM）。

        - 显式 ``@program <id>`` 指令最高优先，直接返回该 id（不受验收门限制——
          用户明确意图，运行失败有 recompile 自愈兜底）；
        - 否则按 match 规则匹配（关键词/正则/优先级）。验收门开启（默认）时只在
          「过验收」的程序池里匹配——无测试或未过的程序仅登记、不自动接管请求。
        未命中返回 None（走默认 loop）。
        """
        if not self._programs:
            return None
        from app.program.router import ProgramRouter
        msg = (message or "").strip()
        if msg.startswith("@program "):
            _tail = msg[len("@program "):].strip()
            return _tail.split()[0] if _tail else None
        if self._require_program_acceptance:
            _pool = [self._programs[p] for p in self._routable_programs
                     if p in self._programs]
            if not _pool:
                return None
            return ProgramRouter.match(message, _pool)
        return ProgramRouter.decide(message, self._programs.values())

    async def run_program(self, pid: str, thread_id: str, user_message: str,
                          model: Optional[str] = None) -> Dict[str, Any]:
        """显式运行某个程序（绕过路由，直接走编译路径）。"""
        async with self._lock_for(thread_id):
            return await self._exec_program(pid, thread_id, user_message, model=model)

    async def _exec_program(self, pid: str, thread_id: str, user_message: str,
                            model: Optional[str] = None,
                            max_recompiles: int = 1) -> Dict[str, Any]:
        """程序运行核心：物化拓扑 → 运行 → 还原默认图。

        由 run_program（持锁）或 _run_impl 路由分支（已持锁）调用，自身不再加锁，
        直接调用 lock-free 的 _run_impl，避免 asyncio.Lock 重入死锁。

        激活层自愈（本次新增，非验证）：
        - **腐烂检测（rot）**：运行前复检程序引用的工具是否仍存在于 registry、拓扑是否
          仍合法；工具被卸载/改名即腐爛。能自愈（有 source_task）则重编译，否则明确报错。
        - **运行失败重编译**：运行结果失败（state.error / error / 挂起 / 无产出）时，若
          程序带 source_task 则把失败原因反馈回模型重编译并重跑，至多 max_recompiles 次；
          无 source_task 或次数耗尽则如实返回失败（绝不兜底伪装成功）。
        """
        art = self._load_program_artifact(pid)
        if art is None:
            print(f"[program-route:{thread_id[-8:]}] 程序 {pid} 未注册，回退默认 loop", flush=True)
            return await self._run_impl(thread_id, user_message, model=model)
        # 并发防护：整段（物化 → 运行 → 还原）都置于实例级程序锁内，避免与另一个
        # 会话的程序运行交错改写 self.app / graph_spec。acquire() 与 try 之间无
        # await，不存在「已持锁却未进入 try」的取消窗口。
        await self._program_lock.acquire()
        self._in_program_run = True
        prev_spec = getattr(self, "graph_spec", None)
        last_res: Dict[str, Any] = {"error": f"程序 {pid} 运行未产出结果"}
        try:
            for attempt in range(max_recompiles + 1):
                # —— 腐烂检测（环境漂移）前置门 ——
                rot = self._check_program_rot(art)
                if rot and art.provenance.compiled_by == "manual":
                    # 手写工件不被 LLM 自动重写（毒回路纪律）：腐烂如实报错，人工修订
                    return {"error": f"程序 {pid} 腐烂（manual 归属，不自动重编译）：{rot}"}
                if rot:
                    if art.provenance.source_task:
                        print(f"[program-rot:{thread_id[-8:]}] 程序 {pid} 腐烂：{rot}；尝试重编译自愈", flush=True)
                        try:
                            art = await self._recompile_program(
                                pid, art.provenance.source_task, feedback=rot, model=model)
                        except Exception as exc:  # noqa: BLE001
                            return {"error": f"程序 {pid} 腐烂且重编译失败：{rot} → {type(exc).__name__}: {exc}"}
                    else:
                        return {"error": f"程序 {pid} 已腐烂且无法自愈（缺少 source_task）：{rot}"}

                self._program_run = {
                    "program_id": art.id,
                    "budget": art.budget.model_dump(),
                }
                # 物化（编译）计时：to_graph_spec + build_graph 是一次性固定开销，
                # 落 ledger 供摊销曲线分母（墙钟 ms；token 维度由 amortize 显式传入）。
                _t0 = time.monotonic()
                self.graph_spec = art.to_graph_spec()   # clobber 修复后这里真正生效
                build_graph(self)
                _ms = round((time.monotonic() - _t0) * 1000, 3)
                try:
                    self.ledger.record_compile(art.id, _ms, len(art.nodes))
                except Exception as _exc:  # noqa: BLE001 - 观测层故障绝不影响主流程
                    logger.debug("[ledger] record_compile skip: %s", _exc)
                print(f"[program-route:{thread_id[-8:]}] 命中程序 {art.id}，物化 {len(art.nodes)} 节点运行（编译 {_ms}ms）", flush=True)
                last_res = await self._run_impl(thread_id, user_message, model=model)

                # —— 运行失败 → 重编译自愈（至多 max_recompiles 次）——
                fail = self._program_run_failed(last_res, thread_id)
                if not fail:
                    return last_res
                if art.provenance.compiled_by == "manual":
                    # 手写工件运行失败：如实返回，不让 LLM 重写人工成果（毒回路纪律）
                    return {"error": f"程序 {pid} 运行失败（manual 归属，不自动重编译）：{fail}"}
                if attempt >= max_recompiles or not art.provenance.source_task:
                    return last_res   # 如实返回失败，不兜底
                print(f"[program-recompile:{thread_id[-8:]}] 运行失败：{fail[:200]}；尝试重编译", flush=True)
                try:
                    art = await self._recompile_program(
                        pid, art.provenance.source_task, feedback=fail, model=model)
                except Exception as exc:  # noqa: BLE001
                    return {"error": f"程序 {pid} 运行失败后重编译失败：{fail} → {type(exc).__name__}: {exc}"}
            return last_res
        finally:
            self._program_lock.release()
            self._in_program_run = False
            self._program_run = None
            self.graph_spec = prev_spec
            try:
                build_graph(self)   # 还原默认拓扑，保证后续 chit-chat 正常
            except Exception as exc:  # noqa: BLE001
                logger.warning("[program-route] 还原默认图失败: %s", exc)

    def _check_program_rot(self, art) -> Optional[str]:
        """程序腐烂检测（环境漂移）。返回腐烂原因字符串或 None。

        当前仅检测最易发的两类腐爛（保持最小可用，不重型）：
        - tool 节点引用的工具已不存在于当前 registry（工具被卸载/改名）；
        - 拓扑合法性复检（防手工改库/版本错配导致的静默失效）。
        registry 不可用时不误报（返回 None，交给运行期真实失败信号）。
        """
        try:
            live = {t.name for t in self.registry.list_tools()}
        except Exception as exc:  # noqa: BLE001
            logger.debug("[rot] registry 不可用，跳过工具存在性检测: %s", exc)
            live = None
        if live is not None:
            missing = sorted({n.tool for n in art.nodes
                              if n.kind == "tool" and n.tool and n.tool not in live})
            if missing:
                return "以下工具节点已不存在于当前环境：" + ", ".join(missing)
        topo = art.validate_topology()
        if topo:
            return "拓扑校验失败：" + "; ".join(topo[:3])
        return None

    async def _recompile_program(self, pid: str, task: str, *,
                                 feedback: Optional[str] = None,
                                 model: Optional[str] = None):
        """用 source_task 重新编译（自愈）。feedback 为上次失败/腐烂原因，注入模型作修正提示。

        重编译成功会原地更新 self._programs[pid]，使后续路由/运行都使用新版工件。
        验收门（fail-closed）同样在重编译后重跑：新版工件只有再过 accept() 才保有
        自动路由资格，未过则从路由池剔除——防止「自愈侧门」绕过 register_program 的
        正门（旧 pid 凭旧版资格路由到未经受检的新工件）。
        """
        tool_names = [t.name for t in self.registry.list_tools()]
        out = await self.produce_program(
            task, tools=tool_names, model=model, register=False, feedback=feedback)
        from app.program.schema import ProgramArtifact
        new_art = ProgramArtifact.model_validate(out)
        if new_art.id != pid:
            # 重编译是「pid 的新版本」：身份必须保持 pid（路由/账本/前端均按 pid 引用）。
            # 模型若漂移输出新 id，强制归属回 pid——否则 _programs 双键 + 旧资格残留。
            logger.warning(
                "[program-recompile] %s 重编译输出 id=%r ≠ pid，强制归属回 pid（身份连续）",
                pid, new_art.id)
            new_art.id = pid
        # 走 register_program 正门：覆盖 _programs[pid] + 重跑验收门（过则入路由池 /
        # 未过则剔除）+ DB 登记。不直接 self._programs[pid] = new_art（那会绕开验收）。
        self.register_program(new_art)
        print(f"[program-recompile:{pid}] 已用 source_task 重编译为 v{new_art.version}（{len(new_art.nodes)} 节点），重新过验收门", flush=True)
        return new_art

    async def run_baseline(self, pid: str, thread_id: str, user_message: str,
                           model: Optional[str] = None) -> Dict[str, Any]:
        """跑一次默认 loop（同任务），把成本记到 ledger 的 ``loop:<pid>`` 标签下。

        供 amortize 当**真摊销分母**（默认 loop 每次全价 vs 编译产物重跑）。
        强制抑制路由前置（置 ``_in_program_run`` 临时为真，复用其「不路由」语义），
        确保走纯默认 loop 而非被重新路由进程序——否则 baseline 会自我污染。
        """
        async with self._lock_for(thread_id):
            self._baseline_pid = pid
            self._in_program_run = True   # 抑制 _run_impl 的路由前置分支
            try:
                return await self._run_impl(thread_id, user_message, model=model)
            finally:
                self._in_program_run = False
                self._baseline_pid = None

    def amortize_program(self, pid: str, runs: int = 10,
                         compile_cost: int = 0,
                         loop_per_run: Optional[int] = None) -> Dict[str, Any]:
        """接通 ledger.amortize：返回该程序的编译摊销曲线。

        - ``compile_cost``：程序作者化/编译的 token 成本（物化本身零 token，默认 0；
          若想体现「设计该程序花了多少 LLM token」可显式传入）。
        - ``loop_per_run``：默认 loop 单次成本；缺省自动取 ledger 里 ``loop:<pid>``
          的均值（需先 run_baseline 跑过）；无 baseline 则退化为程序自身均值并标
          ``baseline_estimated=True``（曲线不可信）。
        """
        return self.ledger.amortize(
            pid, compile_cost=compile_cost, runs=runs, loop_per_run=loop_per_run)

    async def produce_program(self, task: str, *, tools=None, model: Optional[str] = None,
                              register: bool = False,
                              max_retries: int = 2,
                              feedback: Optional[str] = None) -> Dict[str, Any]:
        """Stage 1 生产者：把自然语言任务编译成 ProgramArtifact（compiled_by="llm"）。

        经项目 LLMRouter 调 LLM（默认回退 self._active_model() / configured_default_model()）。
        register=True 时编译成功直接登记为 candidate。返回工件 dict（含 _produced 元信息）。
        ProduceError（重试耗尽 / 模型持续输出非法）由上抛，由 API 层转译，不静默吞掉。
        """
        from app.program.producer import ProgramProducer

        async def _call(messages, m=None):
            # 模型回落：显式 m → 引擎实例默认（构造时由 server.py 设对，无兜底）。
            r = await self.router.chat(messages, model=m or self._active_model())
            return r.content

        producer = ProgramProducer(llm=_call, max_retries=max_retries)
        # ProduceError（重试耗尽 / 模型持续输出非法）直接上抛，由 API 层转成 502 带错误明细
        art = await producer.produce(task, tools=tools, model=model, feedback=feedback)
        out = art.model_dump()
        out["_produced"] = True
        out["_source_task"] = task
        if register:
            try:
                pid = self.register_program(art)
                out["_registered_as"] = pid
            except Exception as exc:  # noqa: BLE001 - 登记失败不影响已编译产物返回
                out["_register_error"] = f"{type(exc).__name__}: {exc}"
        return out

    async def _run_artifact_once(self, art, thread_id: str, user_message: str,
                                 model: Optional[str] = None) -> Dict[str, Any]:
        """物化并真实运行一个工件一次（重编译回路的运行期验证用）。

        与 _exec_program 同款物化路径，但收 artifact 而非 pid（无需先登记）；
        运行后还原默认拓扑，不污染后续请求。运行期异常向上抛，由 _artifact_run_check 收敛。
        """
        prev_spec = getattr(self, "graph_spec", None)
        # 同 _exec_program：物化 + 运行会改写实例级状态（graph_spec / self.app），
        # 必须在程序锁内串行化，否则会与另一会话的程序运行交错踩踏。
        await self._program_lock.acquire()
        self._in_program_run = True   # 抑制 _run_impl 路由前置，强制走本工件拓扑
        try:
            self._program_run = {
                "program_id": art.id,
                "budget": art.budget.model_dump(),
            }
            self.graph_spec = art.to_graph_spec()
            build_graph(self)
            # 标 program_id 进 scratchpad 供账本按程序聚合摊销
            state = self.sessions.get(thread_id)
            if state is not None:
                state.scratchpad["_program_id"] = art.id
            return await self._run_impl(thread_id, user_message, model=model)
        finally:
            self._program_lock.release()
            self._in_program_run = False
            self._program_run = None
            self.graph_spec = prev_spec
            try:
                build_graph(self)   # 还原默认拓扑，保证后续 chit-chat 正常
            except Exception as exc:  # noqa: BLE001
                logger.warning("[program-run-check] 还原默认图失败: %s", exc)

    def _program_run_failed(self, res, thread_id: str) -> Optional[str]:
        """运行结果失败检测（与 _artifact_run_check 同源判定）。返回失败原因或 None。

        失败信号（任一即视为未跑通，需重编译）：
        - 节点失败（state.error 置位，最可靠，先于 res.error 检查）；
        - 返回结果带 error；- 命中 hitl 挂起（pending）；- 无 final_output（reply 空）。
        """
        st = self.sessions.get(thread_id)
        if st is not None and getattr(st, "error", None):
            return f"程序执行出错：{st.error}"
        # 确定性工具失败（invalid_params / 参数校验失败）= 程序的 args 声明错误：
        # 必然复现、不可自愈，放行会让坏程序带着坏参数进自动路由池自我复用
        # （实测 mcp-ecosystem-2026 的 tavily_extract 缺 urls 仍被影子验证放行）。
        # 视为验证不通过，把失败喂回重编译（编译 prompt 已要求填全必填参数）。
        if st is not None:
            for _e in (st.scratchpad.get("tool_calls_log") or []):
                if _e.get("ok") is False and _e.get("error"):
                    _err = str(_e["error"])
                    if "invalid_params" in _err or "参数校验失败" in _err:
                        return (f"工具 {_e.get('name', '?')} 参数校验失败"
                                f"（必填参数缺失或非法）——tool 节点的 args 必须填全"
                                f"该工具 schema 的必填字段")
        if isinstance(res, dict):
            if res.get("error"):
                return f"程序执行出错：{res['error']}"
            if res.get("pending"):
                return "程序执行挂起（hitl 需人工审批），无法自动验证"
            if not res.get("reply"):
                return "程序运行结束但未产出 final_output（reply 为空）"
        return None  # 通过

    async def _artifact_run_check(self, art, thread_id: str, user_message: str,
                                  model: Optional[str] = None) -> Optional[str]:
        """运行期检查：真跑一次工件，返回运行错误字符串或 None（通过）。"""
        try:
            res = await self._run_artifact_once(art, thread_id, user_message, model)
        except Exception as exc:  # noqa: BLE001
            return f"程序执行抛异常：{type(exc).__name__}: {exc}"
        # state.error 信号比 res 的 error 字段更可靠——finalize 有时只回错误摘要、
        # 不带 error key，否则会误判「运行通过」而谎报 _run_verified（真机 run-autumn-ark-1 即此坑）。
        return self._program_run_failed(res, thread_id)

    async def produce_and_run(self, task: str, *, tools=None, model: Optional[str] = None,
                              run_thread_id: str, run_user_message: str,
                              register: bool = False,
                              register_verified: bool = False,
                              max_retries: int = 2) -> Dict[str, Any]:
        """重编译回路接真 run：编译 → 真跑 → 跑挂了把运行错误喂回重编译，闭环。

        区别于 produce_program（仅静态 JSON/schema/拓扑校验）：本方法在每次编译出合法
        工件后，会**真实执行**该程序一次（经 _run_artifact_once 复用引擎），若运行失败则
        把运行错误作为反馈回模型重出，直至跑通或重试耗尽。返回工件 dict（含 _produced /
        _run_verified / attempts / last_run_error 元信息）；重试耗尽返回 error 诊断，不冒泡。

        ``register_verified=True``（对话自动生产通道）：register=True 时以「运行期真跑
        已验证」身份注册（见 register_program.verified_ok），使产出的程序进自动路由池
        自我复用；手动 API produce 保持 False，仍走确定性验收门（fail-closed）。
        """
        from app.program.producer import ProgramProducer, ProduceError

        async def _call(messages, m=None):
            # 模型回落：显式 m → 引擎实例默认（构造时由 server.py 设对，无兜底）。
            r = await self.router.chat(messages, model=m or self._active_model())
            return r.content

        async def _check(art):
            return await self._artifact_run_check(art, run_thread_id, run_user_message, model)

        producer = ProgramProducer(llm=_call, max_retries=max_retries)
        try:
            art = await producer.produce(task, tools=tools, model=model, run_check=_check)
        except ProduceError as exc:
            # 重试耗尽（静态或运行期始终不通过）：返回诊断，不冒泡进 API 主流程
            return {
                "error": "produce_and_run 失败（重试耗尽，静态或运行期始终不通过）",
                "attempts": producer.last_calls,
                "last_run_error": (exc.errors[-1] if exc.errors else ""),
                "details": exc.errors,
                "raw_last": exc.raw,
            }
        out = art.model_dump()
        out["_produced"] = True
        out["_source_task"] = task
        out["_run_verified"] = True   # 走到这里说明至少一次真跑通过
        out["attempts"] = producer.last_calls
        if register:
            try:
                pid = self.register_program(art, verified_ok=register_verified)
                out["_registered_as"] = pid
            except Exception as exc:  # noqa: BLE001
                out["_register_error"] = f"{type(exc).__name__}: {exc}"
        return out

    # —— 对话主链自动生产（产线接通）——
    # 判定词表（宁缺毋滥：自动生产会烧编译成本，只有「疑似多步工具型新任务」才值得）。
    # 排除表：追问/闲聊/延续指令——这些永远不该触发编译。
    _AC_STOP = (
        "继续", "接着", "然后呢", "再说一遍", "详细说", "展开说", "细说", "什么意思",
        "啥意思", "能不能", "可以吗", "是吗", "是吗？", "为什么", "为啥", "凭什么",
        "谢谢你", "谢谢", "再见", "你好", "在吗", "你是谁", "你能做什么", "会做什么",
        "明白了", "了解", "哈哈", "嗯嗯", "好的吧", "换一个", "换种", "重新来",
        "再试一次", "再跑一遍", "再编译", "换个", "上次那个", "刚才那个", "之前说",
    )
    # 任务动词/产出意图（命中计数，≥2 才算候选；含具体工具名则 1 个即候选）
    _AC_TASK_MARKS = (
        "帮我", "请把", "请帮我", "整理", "汇总", "生成", "分析", "统计", "对比",
        "检查", "体检", "汇报", "报告", "做成", "制作", "列出", "找出", "计算",
        "翻译", "总结", "写份", "写一份", "生成一份", "跑一遍", "执行", "抽取",
        "提取", "归档", "分类", "合并", "拆分", "转换成", "可视化", "编译成程序",
    )
    # 具体工具/系统真名（snake_case 等，日常对话几乎不出现 → 单词即强信号）
    _AC_TOOL_NAMES = (
        "memory_tidy", "tavily", "context7", "imagegen", "filesystem", "read_file",
        "write_file", "subagent", "delegate", "sqlite",
    )
    # 日常泛词（高频、咨询/闲聊也常说）：单词出现**不足以**触发，须与任务动词
    # 同现（marks>=1）才算执行意图——实测「搜索和 tavily 有什么区别」「读文件的
    # 时候注意编码问题」这类咨询/闲聊句全靠此层拦截（0 概念漂移、可解释）。
    _AC_TOOL_GENERIC = (
        "查库", "搜一下", "搜索", "读文件", "写文件", "生成图片", "画一张",
        "读出来", "读取", "查一下", "跑一下",
    )
    # 咨询/确认句式（只否决工具信号路径，不否决 marks>=2 的强双动词路径——
    # 「对比 X 和 Y 的区别并整理」是真任务，不能被"区别"一票否决）。
    _AC_CONSULT = (
        "区别", "吗", "是不是", "对不对", "好不好", "有没有", "怎么样",
        "确认下", "确认一下", "什么意思",
    )

    def _looks_programmable(self, message: str) -> bool:
        """判定闸：这条消息是否疑似「可程序化的多步工具型新任务」。

        命中 → 值得现场编译一次程序现产现用；未命中 → 继续走既有 loop。
        设计纪律：宁缺毋滥（编译烧 token，闲聊/追问/短请求绝不触发）。
        """
        msg = (message or "").strip()
        if len(msg) < 12:
            return False
        if msg.startswith(("@program ", "/")):
            return False
        if any(s in msg for s in self._AC_STOP):
            return False
        marks = sum(1 for s in self._AC_TASK_MARKS if s in msg)
        if marks >= 2:
            return True
        # 工具信号路径（单词/泛词）：咨询与确认句式先否决——「搜索和 tavily 有
        # 什么区别」「tavily 支持中文搜索吗」话题高度相关但意图是咨询，embedding
        # 实测切不开（D:\Agent\_embed_gate_probe.py：区间重叠 -0.162），句式是
        # 唯一可靠的反向信号；只否决此路径，不波及 marks>=2 的强执行信号。
        if any(s in msg for s in self._AC_CONSULT):
            return False
        if any(t in msg.lower() for t in self._AC_TOOL_NAMES):
            return True
        generic = any(t in msg for t in self._AC_TOOL_GENERIC)
        return bool(generic and marks >= 1)

    async def _maybe_auto_compile(self, message: str, thread_id: str,
                                  model: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """对话主链自动生产：路由未命中 + 疑似可程序化任务 → 现产现用。

        执行序列（全部在影子线程完成验证，主线程零污染）：
          1. produce_and_run：LLM 编译 → 在 ``ac-*`` 影子线程**真跑验证**（失败反馈重编，
             至多重试耗尽）→ register(verified_ok=True) 进自动路由池；
          2. 验证通过 → 在主线程正式 _exec_program 一次（真结果自然进主会话）；
          3. 编译失败/不可程序化/超限次 → 返回 None，主链无缝降级 loop，绝不阻断对话。
        """
        if not self.enable_auto_compile:
            return None
        if self._ac_attempts.get(thread_id, 0) >= self._ac_max_per_thread:
            return None
        if not self._looks_programmable(message):
            return None
        import uuid as _uuid
        self._ac_attempts[thread_id] = self._ac_attempts.get(thread_id, 0) + 1
        shadow = f"ac-{thread_id[-6:]}-{_uuid.uuid4().hex[:6]}"
        try:
            # 传完整 OpenAPI schema（含参数与必填标注），而非工具名列表：只给名字的话
            # 编译器无从知道必填参数，产出的程序会因 args 缺参在运行期 invalid_params
            # （实测 mcp-ecosystem-2026 的 tavily_extract 缺 urls）。用 _build_tools
            # 的输出（= 模型实际可见的工具集，含 SLOW 过滤），保证"编译即所见"。
            tools = self._build_tools(thread_id) if self.registry else None
            res = await self.produce_and_run(
                message,
                tools=tools, model=model,
                run_thread_id=shadow, run_user_message=message,
                register=True, register_verified=True)
        except Exception as exc:  # noqa: BLE001 - 自动生产任何异常都降级，不阻断对话
            print(f"[auto-compile:{thread_id[-8:]}] 自动生产异常，降级 loop："
                  f"{type(exc).__name__}: {exc}", flush=True)
            return None
        if res.get("error") or not res.get("_run_verified"):
            reason = (res.get("last_run_error") or res.get("error")
                      or "未知原因")[:160]
            print(f"[auto-compile:{thread_id[-8:]}] 编译未通过，降级 loop：{reason}", flush=True)
            return None
        pid = res.get("_registered_as") or res.get("id")
        if not pid:
            return None
        print(f"[auto-compile:{thread_id[-8:]}] 已自产程序 {pid}"
              f"（{res.get('attempts', '?')} 次 LLM 调用，真跑验证通过）→ 正式执行", flush=True)
        return await self._exec_program(pid, thread_id, message, model=model)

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
