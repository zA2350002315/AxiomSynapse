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
    _tool_lock_metrics,  # 进程级共享度量（定义下移到 graph_runtime，此处 re-export 向后兼容）
)
from app.state_schema import sp

logger = logging.getLogger("synapse_agent.agent_engine.guard")

# 工具锁阈值配置：环境变量可调，默认比原始 3/3/5 更宽容（4/4/6）
# 不按模型名枚举分级——模型太多枚举不完，统一用环境变量配置。
# 如需针对特定模型调优，在模型配置 JSON 中加 "lock_tier": "weak|medium|strict" 字段。
import os as _os

_LOCK_TIER_PRESETS = {
    "weak":   {"failure_n": 5, "repeat_n": 5, "semantic_n": 7},   # 弱模型/本地小模型：多给试错空间
    "medium": {"failure_n": 4, "repeat_n": 4, "semantic_n": 6},   # 默认平衡
    "strict": {"failure_n": 3, "repeat_n": 3, "semantic_n": 5},   # 强模型/严格模式：出错即锁
}

# 2026-09-22 性能优化：get_lock_thresholds() 缓存——按 runtime_settings.json 的 mtime
# 缓存结果，避免每个工具调用都读一次小文件。save_runtime_settings() 写入时主动失效。
_lock_thresholds_cache: Dict[str, Any] = {"mtime": None, "result": None}


def invalidate_lock_thresholds_cache() -> None:
    """失效工具锁阈值缓存（settings 写入时调用）。"""
    global _lock_thresholds_cache
    _lock_thresholds_cache = {"mtime": None, "result": None}


def get_lock_thresholds(model_name: str = "", model_config: dict = None) -> dict:
    """返回工具锁阈值。

    优先级：环境变量（ops 覆盖）> runtime_settings.json（UI 可配）> 模型配置 > 默认 medium。
    环境变量也可单独覆盖：SA_TOOL_LOCK_FAILURE_N / SA_TOOL_LOCK_REPEAT_N / SA_TOOL_LOCK_SEMANTIC_N。
    不按模型名自动分级——模型枚举不完，由用户显式配置。

    2026-09-22 性能优化：按 runtime_settings.json mtime 缓存，避免每工具调用都读盘。
    注意：环境变量优先级最高且运行期不变，缓存键只需考虑 settings mtime。
    """
    global _lock_thresholds_cache
    # 环境变量单独覆盖（最高优先级）——如果设置了，结果不依赖 settings，可直接计算
    env_override = any(_os.environ.get(v) for v in
                       ("SA_TOOL_LOCK_TIER", "SA_TOOL_LOCK_FAILURE_N",
                        "SA_TOOL_LOCK_REPEAT_N", "SA_TOOL_LOCK_SEMANTIC_N"))
    if not env_override:
        try:
            from app.settings_store import _CONFIG_PATH as _settings_path
            cur_mtime = _settings_path.stat().st_mtime if _settings_path.exists() else None
        except Exception:
            cur_mtime = None
        if cur_mtime is not None and cur_mtime == _lock_thresholds_cache["mtime"] \
                and _lock_thresholds_cache["result"] is not None:
            return dict(_lock_thresholds_cache["result"])
    # 1. 环境变量（最高优先级，ops 覆盖）
    tier = _os.environ.get("SA_TOOL_LOCK_TIER", "")
    # 2. runtime_settings.json（前端 UI 可配置）
    if not tier:
        try:
            from app.settings_store import load_runtime_settings
            tier = load_runtime_settings().get("tool_lock_tier", "")
        except Exception:
            tier = ""
    # 3. 模型配置显式指定
    if not tier:
        tier = (model_config or {}).get("lock_tier", "")
    # 4. 默认 medium
    if tier not in _LOCK_TIER_PRESETS:
        tier = "medium"
    th = dict(_LOCK_TIER_PRESETS[tier])
    th["tier"] = tier
    # 5. 环境变量单独覆盖（最高优先级）
    for key, env_var in [("failure_n", "SA_TOOL_LOCK_FAILURE_N"),
                         ("repeat_n", "SA_TOOL_LOCK_REPEAT_N"),
                         ("semantic_n", "SA_TOOL_LOCK_SEMANTIC_N")]:
        val = _os.environ.get(env_var)
        if val and val.isdigit():
            th[key] = int(val)
    # 写入缓存（仅当无环境变量覆盖时——环境变量运行期不变，但缓存逻辑更简单）
    if not env_override:
        _lock_thresholds_cache = {"mtime": cur_mtime, "result": dict(th)}
    return th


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
        # 测试运行器（pytest/mocha/jest）跑出完成汇总 = 工具执行成功，
        # 其中的 FAILED/Error:/断言标签都是结果数据（TDD 红阶段本应如此）；
        # 仅当夹带原始 Traceback（运行器自身崩溃）时才拦截。
        test_summary = (" passed", " failed", "passing", "failing", "Tests:", "no tests ran")
        if any(m in text for m in test_summary) and "Traceback (most recent call last)" not in text:
            pass  # 落到下方 hook 前先视为成功的测试报告
        else:
            crash = ("Traceback (most recent call last)", "exit code 1", "Exception raised",
                     "Error:", "error:", "ERROR:", "FAILED")
            if any(m in text for m in crash):
                return "输出含执行失败标记"
        hook = self._verify_hooks.get(tool_name)
        if hook:
            return hook(text)
        return None

    def _check_anomaly(self, state: SynapseState, tool_name: str, ok: bool = True,
                       args: Optional[dict] = None, at: Optional[int] = None,
                       error_code: Optional[str] = None) -> None:
        """异常序列硬锁检测（ASI10 防失控循环）。

        软提示注入通道已于 2026-09-03 整体移除（用户拍板"引擎提醒画蛇添足"），
        本方法只保留止损硬锁副作用：同一工具连续失败 ≥3 或完全相同参数重复 ≥3
        → _stop_lock 锁定该工具，后续调用由 route_tool 拒绝执行（秒返不空转）。

        error_code：工具失败的错误类型。invalid_params（参数校验失败）不计入
        连续失败计数——这是 LLM 传参错误，不是工具本身故障，锁定工具会导致
        联网/搜索等核心能力被误锁（2026-09-10 tavily 被误锁事故）。

        at=log 下标：被检条目在 tool_calls_log 中的位置（2026-09-06 审查新增锚点
        显式化）。tool_node 的 _run_anomaly_locks 对并行 merge 后本轮新增的每条逐一
        检测时传入，避免非末条拿 _log[-1]（别的调用）做同参/语义锚而错位。单测/直调
        不传 → 回落 _log[-1]（兼容既有调用约定）。
        """
        # 参数校验错误不算工具失败：LLM 传参错误 ≠ 工具故障，不触发硬锁
        _lock_ok = ok or error_code == "invalid_params"
        # invalid_params 独立连续计数（不并入工具失败硬锁，避免误锁联网/搜索等核心能力）。
        # 模型连续 5 次传错参数 → 置一次性软锁标志，下一轮由 llm_node 注入"按 schema 修正参数"
        # 提醒（见 llm.py _invalid_params_soft_lock 分支），避免弱模型每轮空烧一次 LLM 试错。
        if error_code == "invalid_params":
            streak = sp.setdefault(state, "_invalid_params_streak", 0) + 1
            sp.set(state, "_invalid_params_streak", streak)
            if streak >= 5 and not sp.get(state, "_invalid_params_soft_lock"):
                sp.set(state, "_invalid_params_soft_lock", tool_name)
                logger.warning("[param-lock] 工具「%s」连续参数错误 %d 次，触发参数软锁 thread=%s",
                               tool_name, streak, state.thread_id[-8:])
        else:
            # 任一非参数错误的调用（成功或真实工具故障）都打断"连续传错"序列
            if sp.get(state, "_invalid_params_streak"):
                sp.set(state, "_invalid_params_streak", 0)
        # 取锁阈值：模型配置 lock_tier > 环境变量 > 默认 medium（不按模型名枚举）
        _model_cfg = getattr(self, "model_config", None) or {}
        _th = get_lock_thresholds(model_config=_model_cfg)
        _fail_n = _th["failure_n"]
        _rep_n = _th["repeat_n"]
        seq = sp.setdefault(state, "_tool_seq", [])
        seq.append((tool_name, _lock_ok))
        # 同一工具连续失败 ≥N 次 → 引擎硬锁（下次调用直接拒绝执行）
        if not _lock_ok and len(seq) >= _fail_n and all(t[0] == tool_name and not t[1] for t in seq[-_fail_n:]):
            # 硬锁：后续该工具调用不再执行（per-state 优先隔离并发子图；同时维护 per-thread 隔离字段）
            sp.set(state, "_stop_lock", tool_name)
            if not sp.get(state, "_subgraph"):  # 子图：只写 per-state 锁，不污染主图共享字段
                self._tool_stop_locks[state.thread_id] = tool_name
            _m = _tool_lock_metrics.setdefault(tool_name, {"failure": 0, "repeat": 0, "semantic": 0, "cleared": 0})
            _m["failure"] += 1
            logger.warning("[tool-lock] 工具「%s」被失败锁锁定（连续失败≥%d，模型=%s）thread=%s",
                           tool_name, _fail_n, _th["tier"], state.thread_id[-8:])
        # 完全相同 (工具+参数) 重复调用 ≥3 次 → 死循环特征，硬锁该工具（与失败锁同机制）
        # 专治『连续成功但无进展』型空转（如反复 code_exec 同样代码却写不出正确文件），
        # 既有 ASI10 只对『连续失败≥3』硬锁，此类若只软提示会空转到步数上限（09-03
        # 软提示通道移除后由硬锁直接补位，见 graph_runtime 拒绝执行）。
        else:
            _log = state.tool_calls_log or []
            if len(_log) >= _rep_n:
                _last = _log[at] if at is not None else _log[-1]
                _lk = (_last.get("name"), _last.get("args_key"))
                _same = [e for e in _log[-6:] if (e.get("name"), e.get("args_key")) == _lk]
                if len(_same) >= _rep_n:
                    sp.set(state, "_stop_lock", tool_name)
                    if not sp.get(state, "_subgraph"):  # 子图只写 per-state 锁
                        self._tool_stop_locks[state.thread_id] = tool_name
                    _m = _tool_lock_metrics.setdefault(tool_name, {"failure": 0, "repeat": 0, "semantic": 0, "cleared": 0})
                    _m["repeat"] += 1
                    logger.warning("[tool-lock] 工具「%s」被重复调用锁锁定（同参≥%d，模型=%s）thread=%s",
                                   tool_name, _rep_n, _th["tier"], state.thread_id[-8:])
        # 语义循环检测（ASI11）：识别『同工具 + 换近义词/等价改写』的重复调用——
        # 精确参数匹配只拦"完全一样"（上面），而弱模型常见"同一检索意图换 7 种说法、
        # 反复改同一文件不同措辞"（对齐 OpenHands StuckDetector / LoopGuard 的语义重复）。
        # 用字符级词袋 Jaccard 相似度（零依赖），工具相同且参数语义相近（非完全相同）→
        # 累计达 _SEM_LOCK_N 硬锁该工具（软提示档随 09-03 通道移除）。
        self._check_semantic_loop(state, tool_name, args, at=at, lock_n=_th["semantic_n"], model_tier=_th["tier"])

    def _check_semantic_loop(self, state, tool_name, args, at: Optional[int] = None,
                             lock_n: int = 5, model_tier: str = "medium"):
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
        if sp.get(state, "_stop_lock") or self._tool_stop_locks.get(state.thread_id):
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
        tot = sp.setdefault(state, "_sem_hits_" + tool_name, 0) + 1
        sp.set(state, "_sem_hits_" + tool_name, tot)
        if tot >= lock_n:
            sp.set(state, "_stop_lock", tool_name)
            if not sp.get(state, "_subgraph"):
                self._tool_stop_locks[state.thread_id] = tool_name
            _m = _tool_lock_metrics.setdefault(tool_name, {"failure": 0, "repeat": 0, "semantic": 0, "cleared": 0})
            _m["semantic"] += 1
            logger.warning("[tool-lock] 工具「%s」被语义循环锁锁定（语义相近≥%d，模型=%s）thread=%s",
                           tool_name, lock_n, model_tier, state.thread_id[-8:])
            return True
        return False


    def _check_thinking_loop(self, state, threshold: int = 2) -> bool:
        """思考重复循环检测+打破：同一段思考连续出现 >=threshold 次 -> 清理上下文重复模式。

        根因：长上下文中模型看到自己历史里重复的 reasoning_content，会继续生成相同
        前缀（上下文诱导循环）。仅注入指令不够，必须同时清理历史中的重复思考。

        动作：
        1. 把 state.messages 中最近几条相同 reasoning_content 替换为占位符（打破模式）
        2. 清空 thinking_logs 中重复条目
        3. 设置 _break_thinking_loop 标记，下一轮注入强制行动指令
        """
        logs = state.thinking_logs or []
        if len(logs) < threshold:
            return False
        recent = [(" ".join((t or "").split())[:80]) for t in logs[-threshold:]]
        if len(set(recent)) > 1:
            return False
        # 相同前缀 -> 思考循环
        loop_prefix = recent[-1]
        # 1. 清理 state.messages 中最近 assistant 消息的重复 reasoning_content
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
        # 2. 清空 thinking_logs 避免重复检测
        state.thinking_logs = []
        # 3. 标记打破循环
        sp.set(state, "_break_thinking_loop", True)
        logger.warning("[think-loop] 检测到思考循环（连续%d次相同，清理历史%d条，thread=%s）",
                       threshold, _cleared, state.thread_id[-8:])
        return True
