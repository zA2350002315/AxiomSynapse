"""guard_mixin.py — 异常检测、止损锁、客观验证相关方法。

从 agent_engine.py 拆分，包含 3 个方法：
- 客观验证（_objective_verify）
- 异常序列硬锁检测（_check_anomaly）
- 语义循环硬锁（_check_semantic_loop）
"""
from __future__ import annotations

import json
import logging
from typing import Optional

from synapse_agent import SynapseState
from app.graph_runtime import (
    _SEM_SIM_WINDOW, _SEM_SIM_FLOOR, _SEM_LOCK_N,
)

logger = logging.getLogger("synapse_agent.agent_engine.guard")


class GuardMixin:
    """异常检测相关方法的 mixin 类。

    与 ToolAgent 主类组合使用，通过 self 访问主类的所有属性和方法。
    """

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
