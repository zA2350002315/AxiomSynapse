"""agent_engine/settings_mixin.py — 运行时设置（分组/计划/步数/HITL）。"""
from __future__ import annotations

from typing import List, Optional

from app.services.hitl_config import VALID_MODES

class SettingsMixin:
    def set_active_groups(self, groups: Optional[List[str]]) -> List[str]:
        """设置全局常驻工具组白名单。"""
        self.active_groups = None if groups is None else set(groups)
        return sorted(self.active_groups) if self.active_groups else []

    def set_thread_no_plan(self, thread_id: str, skip: bool = True) -> None:
        """设置该线程是否跳过 planner 预规划（协作 agent 角色明确，无需拆子任务）。"""
        if skip:
            self._thread_no_plan.add(thread_id)
        else:
            self._thread_no_plan.discard(thread_id)

    def set_thread_tool_groups(self, thread_id: str, groups: Optional[List[str]]) -> None:
        """线程级工具组覆盖（优先于全局 active_groups）。"""
        if groups is None:
            self._thread_tool_groups.pop(thread_id, None)
        else:
            self._thread_tool_groups[thread_id] = set(groups) if groups else set()

    def set_max_steps(self, max_steps: int) -> int:
        """设置每轮步数上限，0 表示不限；已有会话在下一轮使用新设置。"""
        self.max_steps = max(0, int(max_steps))
        return self.max_steps

    def set_hitl_mode(self, mode: str) -> str:
        """设置 HITL 审批模式（前端可切换，即时生效，无需重启）。"""
        if mode not in VALID_MODES:
            return self.hitl_mode
        self.hitl_mode = mode
        _node_ctx = getattr(self, "_node_ctx", None)
        if _node_ctx is not None:
            _node_ctx.hitl_mode = mode
        return self.hitl_mode

