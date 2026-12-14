"""ApprovalService — HITL 审批状态构建、年龄/超时计算与作废清理服务。"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Optional
from uuid import NAMESPACE_OID, uuid5

from synapse_agent import SynapseState
from synapse_agent.keys import INTERRUPT_KEY, TOOL_CALL_KEY
from app.services.state_schema import (
    sp,
    KEY_DEFERRED_CALLS,
    KEY_PENDING_APPROVAL_NODE,
    KEY_PROGRAM_CALL_PENDING,
)
from app.config import get_config


class ApprovalService:
    """显式组合的 HITL 审批管理服务（依赖注入 agent）。"""

    def __init__(self, agent: Any) -> None:
        self._agent = agent

    @staticmethod
    def _pending_approval_result(state: SynapseState) -> dict:
        intr = sp.get(state, INTERRUPT_KEY)
        approval_id = intr.get("approval_id")
        if not approval_id:
            # A checkpoint written before approval IDs must expose the same ID after reload.
            snapshot = json.dumps(intr, sort_keys=True, ensure_ascii=False)
            approval_id = uuid5(NAMESPACE_OID, f"{state.thread_id}:{snapshot}").hex
        return {
            "pending": True,
            "thread_id": state.thread_id,
            "task": intr.get("task"),
            "tool_call": intr.get("payload", {}).get("tool_call"),
            "approval_id": approval_id,
            "requested_at": intr.get("requested_at"),
        }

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
        import sys
        _am = sys.modules.get("app.agent_engine.approval_mixin")
        _dt = getattr(_am, "datetime", datetime) if _am is not None else datetime
        try:
            ts = _dt.fromisoformat(str(raw))
        except (ValueError, TypeError):
            return None
        if ts.tzinfo is None:
            # 防御：理论上 _now_iso 总带时区
            ts = ts.replace(tzinfo=timezone.utc)
        return max(0.0, _dt.now(timezone.utc).timestamp() - ts.timestamp())

    def _approval_timed_out(self, state: SynapseState) -> bool:
        """挂起审批是否已超过 SA_HITL__APPROVAL_TIMEOUT_S（0=关闭，永不超时）。"""
        _agent = self._agent
        ttl = float(get_config().hitl.approval_timeout_s or 0)
        if ttl <= 0:
            return False
        age = _agent._approval_age_s(state)
        return age is not None and age >= ttl

    def _clear_pending_approval(self, state: SynapseState) -> None:
        """作废挂起审批：清 interrupt 与全部"待审批/批次残留"瞬态键（2026-09-11）。

        键集与 route_approval reject 分支保持一致——两条路径（用户显式 reject /
        超时自动 reject）必须清同一批，否则被拒批次的 _deferred_calls 会在后续
        轮次被 tool_node 静默执行。
        """
        _agent = self._agent
        sp.pop(state, INTERRUPT_KEY, None)
        sp.pop(state, TOOL_CALL_KEY, None)
        sp.pop(state, KEY_DEFERRED_CALLS, None)
        sp.pop(state, KEY_PENDING_APPROVAL_NODE, None)
        sp.pop(state, KEY_PROGRAM_CALL_PENDING, None)
        sp.pop(state, "_program_child_wait", None)
        state.tool_calls = None
