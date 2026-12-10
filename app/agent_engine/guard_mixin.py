"""guard_mixin.py — 异常检测薄委派门面（实现位于 services/guard.py）。"""
from __future__ import annotations

from typing import Any, Optional
from synapse_agent import SynapseState
from app.agent_engine.services.guard import (  # noqa: F401 - 向后兼容导出
    GuardService,
    _LOCK_TIER_PRESETS,
    _SEM_LOCK_N,
    _SEM_SIM_FLOOR,
    _SEM_SIM_WINDOW,
    _tool_lock_metrics,
    get_lock_thresholds,
    invalidate_lock_thresholds_cache,
    logger,
)


def _guard(owner: Any) -> GuardService:
    svc = owner.__dict__.get("_guard_service")
    if svc is None:
        svc = GuardService(owner)
        owner.__dict__["_guard_service"] = svc
    return svc


class GuardMixin:
    @property
    def guard_service(self) -> GuardService:
        return _guard(self)

    def _objective_verify(self, tool_name: str, text: str) -> Optional[str]:
        return _guard(self)._objective_verify(tool_name, text)

    def _check_anomaly(self, state: SynapseState, tool_name: str, ok: bool=True, args: Optional[dict]=None, at: Optional[int]=None, error_code: Optional[str]=None) -> None:
        return _guard(self)._check_anomaly(state, tool_name, ok, args, at, error_code)

    def _check_semantic_loop(self, state, tool_name, args, at: Optional[int]=None, lock_n: int=5, model_tier: str='medium'):
        return _guard(self)._check_semantic_loop(state, tool_name, args, at, lock_n, model_tier)

    def _check_thinking_loop(self, state, threshold: int=2) -> bool:
        return _guard(self)._check_thinking_loop(state, threshold)
