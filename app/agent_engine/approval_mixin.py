"""agent_engine/approval_mixin.py — HITL 审批薄委派门面（实现位于 services/approval.py）。"""
from __future__ import annotations

from datetime import datetime, timezone  # noqa: F401 - 兼容测试 monkeypatch.setattr(approval_mixin, "datetime", ...)
from typing import Any, Optional
from synapse_agent import SynapseState
from app.agent_engine.services.approval import ApprovalService


def _appr(owner: Any) -> ApprovalService:
    svc = owner.__dict__.get("_approval_service")
    if svc is None:
        svc = ApprovalService(owner)
        owner.__dict__["_approval_service"] = svc
    return svc


class ApprovalMixin:
    @property
    def approval_service(self) -> ApprovalService:
        return _appr(self)

    @staticmethod
    def _pending_approval_result(state: SynapseState) -> dict:
        return ApprovalService._pending_approval_result(state)

    @staticmethod
    def _approval_age_s(state: SynapseState) -> Optional[float]:
        return ApprovalService._approval_age_s(state)

    def _approval_timed_out(self, state: SynapseState) -> bool:
        return _appr(self)._approval_timed_out(state)

    def _clear_pending_approval(self, state: SynapseState) -> None:
        return _appr(self)._clear_pending_approval(state)
