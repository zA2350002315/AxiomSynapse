"""agent_engine/adapter_mixin.py — MCP 适配器薄委派门面（实现位于 services/adapter.py）。"""
from __future__ import annotations

import logging
from typing import Any, List, Optional

from app.agent_engine.services.adapter import AdapterService
from app.mcp_adapter import MCPToolAdapter

logger = logging.getLogger("synapse_agent.agent_engine")


def _adp(owner: Any) -> AdapterService:
    svc = owner.__dict__.get("_adapter_service")
    if svc is None:
        svc = AdapterService(owner)
        owner.__dict__["_adapter_service"] = svc
    return svc


class AdapterMixin:
    @property
    def adapter_service(self) -> AdapterService:
        return _adp(self)

    def _apply_adapter_sensitive(self, adapter: 'MCPToolAdapter') -> set:
        return _adp(self)._apply_adapter_sensitive(adapter)

    async def _try_reconnect_dead_adapters(self, sources: Optional[set]=None) -> None:
        return await _adp(self)._try_reconnect_dead_adapters(sources)

    async def add_mcp_adapter(self, adapter: 'MCPToolAdapter') -> List[str]:
        return await _adp(self).add_mcp_adapter(adapter)

    async def remove_mcp_adapter(self, name: str) -> None:
        return await _adp(self).remove_mcp_adapter(name)
