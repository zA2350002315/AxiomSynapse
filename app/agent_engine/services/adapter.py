"""AdapterService — MCP 适配器热挂载、卸载、敏感标记与断线重连服务。"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from app.mcp.adapter import MCPToolAdapter

logger = logging.getLogger("synapse_agent.agent_engine")

class AdapterService:
    """显式组合的 MCP 适配器生命周期服务（依赖注入 agent）。"""

    def __init__(self, agent: Any) -> None:
        self._agent = agent

    def _apply_adapter_sensitive(self, adapter: "MCPToolAdapter") -> set:
        """把 adapter 在 mcp.json 声明的敏感工具并入审批名单（2026-09-11 Bug4）。"""
        _agent = self._agent
        applied = set(getattr(adapter, "sensitive_applied", None) or set())
        if applied:
            _agent.sensitive |= applied
        return applied

    async def _try_reconnect_dead_adapters(self, sources: Optional[set] = None) -> None:
        """死组自动恢复：每个 _run_impl 开头调用。"""
        _agent = self._agent
        now = time.time()
        candidates: Dict[str, MCPToolAdapter] = {}
        for source in _agent._dead_groups():
            a = _agent._adapter_by_source.get(source)
            if a is not None:
                candidates[source] = a
        candidates.update(_agent._adapter_start_failed)
        if not candidates:
            return
        for source, adapter in candidates.items():
            if sources is not None and source not in sources:
                continue
            if source in _agent._adapter_reconnecting:
                continue  # 另一会话的 run 正在重连该 adapter
            last_fail = _agent._adapter_last_failure.get(source, 0)
            if now - last_fail < 30:
                continue  # too soon, wait for next round
            _agent._adapter_last_failure[source] = now  # throttle: mark attempt time
            _agent._adapter_reconnecting.add(source)
            try:
                old_names = [s.name for s in _agent.registry.list_tools() if s.source == source]
                ok = await adapter.reconnect()
                if not ok:
                    continue
                for tname in old_names:
                    try:
                        _agent.registry.unregister(tname)
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    adapter.register_to_synapse(_agent.registry)
                    _agent._apply_adapter_sensitive(adapter)
                except Exception as _e:  # noqa: BLE001
                    logger.warning(f"[mcp] re-register failed after reconnect ({source}): {_e}")
                    continue
                _agent._adapter_by_source[source] = adapter
                _agent._adapter_start_failed.pop(source, None)
                if adapter not in _agent._adapters:
                    _agent._adapters.append(adapter)
                _agent._adapter_last_failure.pop(source, None)
                _agent._global_group_failures.pop(source, None)
                for tid in list(_agent._group_failures.keys()):
                    _agent._group_failures[tid].pop(source, None)
                logger.info(f"[mcp] adapter '{source}' recovered, tools re-registered")
            finally:
                _agent._adapter_reconnecting.discard(source)

    async def add_mcp_adapter(self, adapter: "MCPToolAdapter") -> List[str]:
        """运行时动态接入一个 MCP server（子 Agent 等）：握手 + 注册其全部工具。"""
        _agent = self._agent
        await adapter.initialize()
        names = adapter.register_to_synapse(_agent.registry)
        _agent._apply_adapter_sensitive(adapter)  # mcp.json 声明的敏感工具并入审批名单
        _agent._adapters.append(adapter)
        _agent._adapter_by_source[adapter.name] = adapter
        _agent._adapter_start_failed.pop(adapter.name, None)
        _agent._adapter_last_failure.pop(adapter.name, None)
        _agent._global_group_failures.pop(adapter.name, None)
        for tid in list(_agent._group_failures.keys()):
            _agent._group_failures[tid].pop(adapter.name, None)
        return names

    async def remove_mcp_adapter(self, name: str) -> None:
        """运行时移除并关闭一个已接入的 MCP server，注销其全部工具。"""
        _agent = self._agent
        removed = [s.name for s in _agent.registry.list_tools() if s.source == name]
        for tname in removed:
            _agent.registry.unregister(tname)
        removed_adapter = None
        for i, a in enumerate(_agent._adapters):
            if a.name == name:
                removed_adapter = a
                await a.close()
                _agent._adapters.pop(i)
                break
        if removed_adapter is None:
            removed_adapter = _agent._adapter_start_failed.get(name)
            if removed_adapter is not None:
                await removed_adapter.close()
        if removed_adapter is not None:
            applied = set(getattr(removed_adapter, "sensitive_applied", ()) or ())
            still_marked: set = set()
            for oa in _agent._adapters:
                still_marked |= set(getattr(oa, "sensitive_applied", ()) or ())
            from app.agent_engine import DEFAULT_SENSITIVE
            _agent.sensitive -= (applied - DEFAULT_SENSITIVE - still_marked)
        _agent._adapter_by_source.pop(name, None)
        _agent._adapter_start_failed.pop(name, None)
        _agent._adapter_last_failure.pop(name, None)
        _agent._global_group_failures.pop(name, None)
        for tid in list(_agent._group_failures.keys()):
            _agent._group_failures[tid].pop(name, None)
        if _agent.active_groups and name in _agent.active_groups:
            _agent.active_groups.discard(name)
