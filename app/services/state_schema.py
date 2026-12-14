"""state_schema.py — scratchpad 键名常量 + TypedDict 类型约束 + 类型安全访问器。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, TypedDict, cast

KEY_PLAN = "plan"
KEY_PLAN_ORIGIN = "plan_origin"
KEY_PLAN_INCOMPLETE = "plan_incomplete"
KEY_DONE = "done"
KEY_TOOL_CALLS = "tool_calls"
KEY_TOOL_CALLS_LOG = "tool_calls_log"
KEY_TOOLS_USED = "tools_used"
KEY_THINKING_LOGS = "thinking_logs"
KEY_GENERATED_IMAGES = "generated_images"
KEY_SKILLS_USED = "skills_used"
KEY_USED_MEMORIES = "used_memories"
KEY_HISTORY_SUMMARY = "history_summary"
KEY_PARALLEL_GROUPS = "parallel_groups"
KEY_ENGINE_WARNS = "engine_warns"  # 即 ENGINE_WARNS_KEY

KEY_TOTAL_TOKENS = "total_tokens"
KEY_INPUT_TOKENS = "input_tokens"
KEY_CACHE_READ_TOKENS = "cache_read_tokens"
KEY_CACHE_CREATION_TOKENS = "cache_creation_tokens"
KEY_TOOL_CACHE_HITS = "_tool_cache_hits"

KEY_COMPRESS_COUNT = "_compress_count"
KEY_REPLAN_COUNT = "_replan_count"
KEY_TOOL_FAIL_STREAK = "_tool_fail_streak"
KEY_VERIFY_ATTEMPTS = "_verify_attempts"
KEY_EMPTY_YIELD_STREAK = "_empty_yield_streak"
KEY_GATED_DENIALS = "_gated_denials"
KEY_EXPLORE_READS = "_explore_reads"

KEY_SUBGRAPH = "_subgraph"
KEY_STOP_LOCK = "_stop_lock"
KEY_TRUNCATED = "_truncated"
KEY_BUDGET_HIT = "_budget_hit"
KEY_BUDGET_KIND = "_budget_kind"
KEY_CONTEXT_OVERFLOW = "_context_overflow"
KEY_LLM_TIMEOUT = "_llm_timeout"
KEY_LLM_ERROR = "_llm_error"
KEY_FORCE_REPLAN = "_force_replan"
KEY_REPLAN_REASON = "_replan_reason"
KEY_FORCED_WRAPUP = "_forced_wrapup"
KEY_BREAK_THINKING_LOOP = "_break_thinking_loop"
KEY_DUP_SIG = "_dup_sig"
KEY_STEP_BUDGET_HINTED = "_step_budget_hinted"
KEY_UNVERIFIED_ANSWER = "_unverified_answer"
KEY_ESCALATING = "_escalating"
KEY_CTX_RESET = "_ctx_reset"
KEY_PLANNER_TIMEOUT = "_planner_timeout"
KEY_RETRIEVAL_HINTED = "_retrieval_hinted"
KEY_RESUMED_TASK = "_resumed_task"

KEY_PROGRAM_ID = "_program_id"
KEY_PROGRAM_BUDGET = "_program_budget"
KEY_PROGRAM_DEADLINE = "_program_deadline"
KEY_PROGRAM_TOKENS = "_program_tokens"
KEY_PROGRAM_CURRENT = "_program_current"
KEY_PROGRAM_CALL_PENDING = "_program_call_pending"
KEY_NODE_CFG = "_node_cfg"
KEY_NODE_OUT = "_node_out"

KEY_DEFERRED_CALLS = "_deferred_calls"
KEY_PENDING_APPROVAL_NODE = "_pending_approval_node"
KEY_PARALLEL_RESULTS = "_parallel_results"
KEY_RECENT_TOOL_SIGS = "_recent_tool_sigs"
KEY_LAST_FAILED_TOOL = "_last_failed_tool"
KEY_A2A_DELEGATIONS = "_a2a_delegations"
KEY_TOOL_TOKENS = "_tool_tokens"

KEY_VERIFY_ISSUE = "_verify_issue"
KEY_VERIFY_EXHAUSTED = "_verify_exhausted"
KEY_EXECUTION_STRATEGY = "_execution_strategy"

KEY_LAST_COMPRESS = "_last_compress"
KEY_COMPRESS_HISTORY = "_compress_history"

KEY_EXPLORE_NUDGE = "explore_nudge"
KEY_VERIFY_WARNINGS = "verify_warnings"
KEY_TOOL_RESULT = "tool_result"

class ScratchpadData(TypedDict, total=False):
    """scratchpad 的完整类型约束。"""
    plan: List[Dict[str, Any]]
    plan_origin: str
    plan_incomplete: List[str]
    done: bool
    tool_calls: List[Dict[str, Any]]
    tool_calls_log: List[Dict[str, Any]]
    tools_used: List[str]
    thinking_logs: List[str]
    generated_images: List[str]
    skills_used: List[str]
    used_memories: List[str]
    history_summary: str
    parallel_groups: List[List[str]]
    engine_warns: List[str]

    total_tokens: int
    input_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    _tool_cache_hits: int

    _compress_count: int
    _replan_count: int
    _tool_fail_streak: int
    _verify_attempts: int
    _empty_yield_streak: int
    _gated_denials: int
    _explore_reads: int

    _subgraph: bool
    _stop_lock: Optional[str]
    _truncated: bool
    _budget_hit: bool
    _budget_kind: str
    _context_overflow: bool
    _llm_timeout: bool
    _llm_error: str
    _force_replan: bool
    _replan_reason: str
    _forced_wrapup: bool
    _break_thinking_loop: bool
    _dup_sig: str
    _step_budget_hinted: bool
    _unverified_answer: bool
    _escalating: bool
    _ctx_reset: Dict[str, Any]
    _planner_timeout: bool
    _retrieval_hinted: bool
    _resumed_task: str

    _program_id: str
    _program_budget: Dict[str, Any]
    _program_deadline: float
    _program_tokens: int
    _program_current: str
    _program_call_pending: bool
    _node_cfg: Dict[str, Any]
    _node_out: Dict[str, str]

    _deferred_calls: List[Dict[str, Any]]
    _pending_approval_node: str
    _approval_receipt: Dict[str, Any]
    _parallel_results: List[str]
    _recent_tool_sigs: List[str]
    _last_failed_tool: str
    _a2a_delegations: List[Dict[str, Any]]
    _tool_tokens: set

    _verify_issue: str
    _verify_exhausted: str
    _execution_strategy: Dict[str, Any]
    _acceptance_feedback_done: bool

    _last_compress: Dict[str, Any]
    _compress_history: List[Dict[str, Any]]

    explore_nudge: str
    verify_warnings: List[str]
    tool_result: Any

class _ScratchpadAccessor:
    """scratchpad 类型安全访问器。"""

    @staticmethod
    def get(state: Any, key: str, default: Any = None) -> Any:
        """类型安全的 scratchpad.get。"""
        if key in getattr(type(state), "model_fields", {}):
            return getattr(state, key)
        return state.scratchpad.get(key, default)

    @staticmethod
    def set(state: Any, key: str, value: Any) -> None:
        """类型安全的 scratchpad[key] = value。"""
        if key in getattr(type(state), "model_fields", {}):
            setattr(state, key, value)
            state.scratchpad.pop(key, None)
        else:
            state.scratchpad[key] = value

    @staticmethod
    def pop(state: Any, key: str, default: Any = None) -> Any:
        """类型安全的 scratchpad.pop。"""
        field = getattr(type(state), "model_fields", {}).get(key)
        if field is not None:
            old = getattr(state, key)
            setattr(state, key, field.get_default(call_default_factory=True))
            state.scratchpad.pop(key, None)
            return old
        return state.scratchpad.pop(key, default)

    @staticmethod
    def has(state: Any, key: str) -> bool:
        """键存在性检查。"""
        return key in getattr(type(state), "model_fields", {}) or key in state.scratchpad

    @staticmethod
    def setdefault(state: Any, key: str, default: Any = None) -> Any:
        """类型安全的 scratchpad.setdefault（返回该键的当前值）。"""
        if key in getattr(type(state), "model_fields", {}):
            if getattr(state, key) is None:
                setattr(state, key, default)
            return getattr(state, key)
        return state.scratchpad.setdefault(key, default)

    @staticmethod
    def inc(state: Any, key: str, amount: int = 1) -> int:
        """计数器自增，返回新值。"""
        new_val = _ScratchpadAccessor.get(state, key, 0) + amount
        _ScratchpadAccessor.set(state, key, new_val)
        return new_val

    @staticmethod
    def append(state: Any, key: str, value: Any) -> None:
        """列表追加（自动初始化空列表）。"""
        lst = _ScratchpadAccessor.setdefault(state, key, [])
        lst.append(value)

    @staticmethod
    def typed(state: Any) -> ScratchpadData:
        """返回类型化视图（仅静态类型，运行时仍是原 dict）。"""
        return cast(ScratchpadData, state.scratchpad)

sp = _ScratchpadAccessor()
