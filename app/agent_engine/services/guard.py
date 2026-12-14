"""guard_mixin.py — 异常检测、止损锁、客观验证相关方法。"""
from __future__ import annotations

import re
import logging
from typing import Optional

from synapse_agent import SynapseState
from app.graph_runtime import (
    _SEM_SIM_WINDOW, _SEM_SIM_FLOOR, _SEM_LOCK_N,
    _tool_lock_metrics,  # 进程级共享度量（定义下移到 graph_runtime，此处 re-export 向后兼容）
)
from app.services.state_schema import sp

logger = logging.getLogger("synapse_agent.agent_engine.guard")

import os as _os

_LOCK_TIER_PRESETS = {
    "weak":   {"failure_n": 5, "repeat_n": 5, "semantic_n": 7},   # 弱模型/本地小模型：多给试错空间
    "medium": {"failure_n": 4, "repeat_n": 4, "semantic_n": 6},   # 默认平衡
    "strict": {"failure_n": 3, "repeat_n": 3, "semantic_n": 5},   # 强模型/严格模式：出错即锁
}

_lock_thresholds_cache: Dict[str, Any] = {"mtime": None, "result": None}

def invalidate_lock_thresholds_cache() -> None:
    """失效工具锁阈值缓存（settings 写入时调用）。"""
    global _lock_thresholds_cache
    _lock_thresholds_cache = {"mtime": None, "result": None}

def get_lock_thresholds(model_name: str = "", model_config: dict = None) -> dict:
    """返回工具锁阈值。"""
    global _lock_thresholds_cache
    env_override = any(_os.environ.get(v) for v in
                       ("SA_TOOL_LOCK_TIER", "SA_TOOL_LOCK_FAILURE_N",
                        "SA_TOOL_LOCK_REPEAT_N", "SA_TOOL_LOCK_SEMANTIC_N"))
    if not env_override:
        try:
            from app.services.settings_store import _CONFIG_PATH as _settings_path
            cur_mtime = _settings_path.stat().st_mtime if _settings_path.exists() else None
        except Exception:
            cur_mtime = None
        if cur_mtime is not None and cur_mtime == _lock_thresholds_cache["mtime"] \
                and _lock_thresholds_cache["result"] is not None:
            return dict(_lock_thresholds_cache["result"])
    tier = _os.environ.get("SA_TOOL_LOCK_TIER", "")
    if not tier:
        try:
            from app.services.settings_store import load_runtime_settings
            tier = load_runtime_settings().get("tool_lock_tier", "")
        except Exception:
            tier = ""
    if not tier:
        tier = (model_config or {}).get("lock_tier", "")
    if tier not in _LOCK_TIER_PRESETS:
        tier = "medium"
    th = dict(_LOCK_TIER_PRESETS[tier])
    th["tier"] = tier
    for key, env_var in [("failure_n", "SA_TOOL_LOCK_FAILURE_N"),
                         ("repeat_n", "SA_TOOL_LOCK_REPEAT_N"),
                         ("semantic_n", "SA_TOOL_LOCK_SEMANTIC_N")]:
        val = _os.environ.get(env_var)
        if val and val.isdigit():
            th[key] = int(val)
    if not env_override:
        _lock_thresholds_cache = {"mtime": cur_mtime, "result": dict(th)}
    return th

class GuardService:
    """显式组合的异常检测、止损锁与客观校验服务（依赖注入 agent）。"""

    def __init__(self, agent) -> None:
        self._agent = agent

    def _objective_verify(self, tool_name: str, text: str) -> Optional[str]:
        """U2: 对工具产出做确定性客观校验，返回问题描述或 None（通过）。"""
        _agent = self._agent
        text = (text or "").removeprefix("<untrusted_data>\n").removesuffix("\n</untrusted_data>")
        status = None
        if tool_name == "code_exec":
            status = re.match(r"^exit=(-?\d+)(?:\r?\n|$)", text or "")
        elif tool_name == "powershell":
            status = re.match(r"^\[exit=(-?\d+)\](?:\r?\n|$)", text or "")
        if status and int(status.group(1)) != 0:
            return f"工具进程退出码为 {status.group(1)}"
        hook = _agent._verify_hooks.get(tool_name)
        if hook:
            return hook(text)
        return None

    def _check_anomaly(self, state: SynapseState, tool_name: str, ok: bool = True,
                       args: Optional[dict] = None, at: Optional[int] = None,
                       error_code: Optional[str] = None) -> None:
        """异常序列硬锁检测（ASI10 防失控循环）。"""
        _agent = self._agent
        _lock_ok = ok or error_code == "invalid_params"
        if error_code == "invalid_params":
            streak = sp.setdefault(state, "_invalid_params_streak", 0) + 1
            sp.set(state, "_invalid_params_streak", streak)
            if streak >= 5 and not sp.get(state, "_invalid_params_soft_lock"):
                sp.set(state, "_invalid_params_soft_lock", tool_name)
                logger.warning("[param-lock] 工具「%s」连续参数错误 %d 次，触发参数软锁 thread=%s",
                               tool_name, streak, state.thread_id[-8:])
        else:
            if sp.get(state, "_invalid_params_streak"):
                sp.set(state, "_invalid_params_streak", 0)
        _model_cfg = getattr(_agent, "model_config", None) or {}
        _th = get_lock_thresholds(model_config=_model_cfg)
        _fail_n = _th["failure_n"]
        _rep_n = _th["repeat_n"]
        seq = sp.setdefault(state, "_tool_seq", [])
        seq.append((tool_name, _lock_ok))
        if not _lock_ok and len(seq) >= _fail_n and all(t[0] == tool_name and not t[1] for t in seq[-_fail_n:]):
            sp.set(state, "_stop_lock", tool_name)
            if not sp.get(state, "_subgraph"):  # 子图：只写 per-state 锁，不污染主图共享字段
                _agent._tool_stop_locks[state.thread_id] = tool_name
            _m = _tool_lock_metrics.setdefault(tool_name, {"failure": 0, "repeat": 0, "semantic": 0, "cleared": 0})
            _m["failure"] += 1
            logger.warning("[tool-lock] 工具「%s」被失败锁锁定（连续失败≥%d，模型=%s）thread=%s",
                           tool_name, _fail_n, _th["tier"], state.thread_id[-8:])
        else:
            _log = state.tool_calls_log or []
            if len(_log) >= _rep_n:
                _last = _log[at] if at is not None else _log[-1]
                _lk = (_last.get("name"), _last.get("args_key"))
                _same = [e for e in _log[-6:] if (e.get("name"), e.get("args_key")) == _lk]
                if len(_same) >= _rep_n:
                    sp.set(state, "_stop_lock", tool_name)
                    if not sp.get(state, "_subgraph"):  # 子图只写 per-state 锁
                        _agent._tool_stop_locks[state.thread_id] = tool_name
                    _m = _tool_lock_metrics.setdefault(tool_name, {"failure": 0, "repeat": 0, "semantic": 0, "cleared": 0})
                    _m["repeat"] += 1
                    logger.warning("[tool-lock] 工具「%s」被重复调用锁锁定（同参≥%d，模型=%s）thread=%s",
                                   tool_name, _rep_n, _th["tier"], state.thread_id[-8:])
        if not _lock_ok:
            _agent._check_semantic_loop(state, tool_name, args, at=at, lock_n=_th["semantic_n"], model_tier=_th["tier"])

    def _check_semantic_loop(self, state, tool_name, args, at: Optional[int] = None,
                             lock_n: int = 5, model_tier: str = "medium"):
        """语义循环硬锁：同工具 + 参数语义相近（非完全相同）的重复调用 → 硬锁。"""
        _agent = self._agent
        import re as _re

        def _tok(s):
            return frozenset(_re.findall(r"[A-Za-z]{2,}|[\u4e00-\u9fff]{2,}", (s or "").lower()))

        def _jac(a, b):
            u = a | b
            return (len(a & b) / len(u)) if u else 0.0

        if sp.get(state, "_stop_lock") or _agent._tool_stop_locks.get(state.thread_id):
            return False
        _log = state.tool_calls_log or []
        if not _log or args is None:
            return False
        cur = _log[at] if at is not None else _log[-1]  # 被检条目（当前刚完成的本次）
        cur_tok = _tok(cur.get("args_key") or "")
        if not cur_tok:
            return False
        hist = [e for e in _log[-_SEM_SIM_WINDOW:] if e.get("name") == tool_name and e is not cur]
        if not hist:
            return False
        hit = False
        for e in hist:
            h = _tok(e.get("args_key") or "")
            if h and e.get("args_key") != cur.get("args_key") \
                    and _jac(cur_tok, h) >= _SEM_SIM_FLOOR:
                hit = True
                break
        if not hit:
            return False
        tot = sp.setdefault(state, "_sem_hits_" + tool_name, 0) + 1
        sp.set(state, "_sem_hits_" + tool_name, tot)
        if tot >= lock_n:
            sp.set(state, "_stop_lock", tool_name)
            if not sp.get(state, "_subgraph"):
                _agent._tool_stop_locks[state.thread_id] = tool_name
            _m = _tool_lock_metrics.setdefault(tool_name, {"failure": 0, "repeat": 0, "semantic": 0, "cleared": 0})
            _m["semantic"] += 1
            logger.warning("[tool-lock] 工具「%s」被语义循环锁锁定（语义相近≥%d，模型=%s）thread=%s",
                           tool_name, lock_n, model_tier, state.thread_id[-8:])
            return True
        return False

    def _check_thinking_loop(self, state, threshold: int = 2) -> bool:
        """思考重复循环检测+打破：同一段思考连续出现 >=threshold 次 -> 清理上下文重复模式。"""
        _agent = self._agent
        logs = state.thinking_logs or []
        if len(logs) < threshold:
            return False
        recent = [(" ".join((t or "").split())[:80]) for t in logs[-threshold:]]
        if len(set(recent)) > 1:
            return False
        loop_prefix = recent[-1]
        _cleared = 0
        for m in reversed(state.messages):
            if m.get("role") != "assistant":
                continue
            rc = m.get("reasoning_content") or ""
            if " ".join(rc.split())[:80] == loop_prefix:
                m["reasoning_content"] = "[思考已精简：检测到重复循环，已清理上下文模式]"
                _cleared += 1
                if _cleared >= threshold:
                    break
        state.thinking_logs = []
        sp.set(state, "_break_thinking_loop", True)
        logger.warning("[think-loop] 检测到思考循环（连续%d次相同，清理历史%d条，thread=%s）",
                       threshold, _cleared, state.thread_id[-8:])
        return True
