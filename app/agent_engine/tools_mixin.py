"""tools_mixin.py — 工具目录薄委派门面（实现位于 services/tools.py）。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional
from app.agent_engine.services.tools import ToolCatalogService, logger  # noqa: F401


def _tools(owner: Any) -> ToolCatalogService:
    svc = owner.__dict__.get("_tool_catalog_service")
    if svc is None:
        svc = ToolCatalogService(owner)
        owner.__dict__["_tool_catalog_service"] = svc
    return svc


class ToolsMixin:
    SLOW_TOOL_HINT = ToolCatalogService.SLOW_TOOL_HINT
    TOOL_USAGE_HINT = ToolCatalogService.TOOL_USAGE_HINT
    DEFAULT_ACTIVE_GROUPS = ToolCatalogService.DEFAULT_ACTIVE_GROUPS
    TRANSPORT_MARKERS = ToolCatalogService.TRANSPORT_MARKERS
    _TRANSPORT_HINTS = ToolCatalogService._TRANSPORT_HINTS
    _THREAD_LOCKS_MAX = ToolCatalogService._THREAD_LOCKS_MAX

    @property
    def tool_catalog_service(self) -> ToolCatalogService:
        return _tools(self)

    def _catalog_prompt(self, thread_id: Optional[str]=None) -> str:
        return _tools(self)._catalog_prompt(thread_id)

    def _skill_directory(self) -> str:
        return _tools(self)._skill_directory()

    def _dead_groups(self, thread_id: Optional[str]=None) -> set:
        return _tools(self)._dead_groups(thread_id)

    @classmethod
    def _is_transport_failure(cls, error: Optional[str]) -> bool:
        return ToolCatalogService._is_transport_failure(error)

    def _build_tools(self, thread_id: Optional[str]=None) -> List[Dict[str, Any]]:
        return _tools(self)._build_tools(thread_id)

    def _lock_for(self, thread_id: str) -> asyncio.Lock:
        return _tools(self)._lock_for(thread_id)
