"""AdapterService — MCP 适配器热挂载、卸载、敏感标记与断线重连服务。"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from app.mcp_adapter import MCPToolAdapter

logger = logging.getLogger("synapse_agent.agent_engine")


class AdapterService:
    """显式组合的 MCP 适配器生命周期服务（依赖注入 agent）。"""

    def __init__(self, agent: Any) -> None:
        self._agent = agent

    def _apply_adapter_sensitive(self, adapter: "MCPToolAdapter") -> set:
        """把 adapter 在 mcp.json 声明的敏感工具并入审批名单（2026-09-11 Bug4）。

        自定义 MCP 的写操作工具不在硬编码 DEFAULT_SENSITIVE 内；adapter
        register_to_synapse 后 sensitive_applied 为实际注册成功且被标记的名字。
        start / 热挂载 / 重连三条注册路径统一经此生效，前端工具清单的
        sensitive/needs_approval 随之自动反映。
        """
        _agent = self._agent
        applied = set(getattr(adapter, "sensitive_applied", None) or set())
        if applied:
            _agent.sensitive |= applied
        return applied

    async def _try_reconnect_dead_adapters(self, sources: Optional[set] = None) -> None:
        """死组自动恢复：每个 _run_impl 开头调用。

        ``sources`` 为本轮实际可用的 MCP 组；``None`` 保持重连全部的管理语义。

        两类候选，统一 30s 节流（距上次失败/尝试）：
        1. 运行中崩溃的 adapter（在 _adapter_by_source，组被 _dead_groups 判定下线）；
        2. 启动即失败的 adapter（_adapter_start_failed，从未注册过工具）。
        成功：按注册表里该 source 的**旧工具名**注销（不能用 reconnect 后的新
        _tools——server 工具集变化时旧名会残留），再注册新清单，清零全部失败计数。
        失败：保持下线，下一轮再试。并发防护：多会话同时 run 时同一 adapter
        只允许一个重连尝试。
        """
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
                # 旧工具名以注册表实际归属为准（reconnect 后 adapter._tools 已是新清单）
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
                # 恢复成功：转入活动映射，清除失败计数（per-thread + 全局）与节流时间戳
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
        """运行时动态接入一个 MCP server（子 Agent 等）：握手 + 注册其全部工具。

        返回注册的工具名列表；接入后 ``_catalog_prompt`` 自动展示新工具组。
        """
        _agent = self._agent
        await adapter.initialize()
        names = adapter.register_to_synapse(_agent.registry)
        _agent._apply_adapter_sensitive(adapter)  # mcp.json 声明的敏感工具并入审批名单
        _agent._adapters.append(adapter)
        # 维护重连映射与故障状态（2026-09-11）：热挂载的自定义连接器同样是共享
        # 物理资源，运行时崩溃后必须能被 _try_reconnect_dead_adapters 自动恢复；
        # 新接入视为健康，清掉同名旧 server 残留的失败计数/节流/启动失败登记。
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
        # 仅在 _adapter_start_failed（启动失败从未进 _adapters）的候选也要关闭
        if removed_adapter is None:
            removed_adapter = _agent._adapter_start_failed.get(name)
            if removed_adapter is not None:
                await removed_adapter.close()
        # 撤销其贡献的敏感工具标记（2026-09-11 Bug4）：仍被其他在线 adapter 声明
        # 的名字保留；硬编码 DEFAULT_SENSITIVE 永不因卸载连接器而被撤销。
        if removed_adapter is not None:
            applied = set(getattr(removed_adapter, "sensitive_applied", ()) or ())
            still_marked: set = set()
            for oa in _agent._adapters:
                still_marked |= set(getattr(oa, "sensitive_applied", ()) or ())
            from app.agent_engine import DEFAULT_SENSITIVE
            _agent.sensitive -= (applied - DEFAULT_SENSITIVE - still_marked)
        # 同步摘除重连/故障账本（2026-09-11 Bug5）：否则被移除的 source 仍留在
        # _dead_groups（计数残留）与 _adapter_by_source（adapter 已 close）里，
        # 下一轮 run 会被重连逻辑"复活"一个用户明确卸载的 server。
        _agent._adapter_by_source.pop(name, None)
        _agent._adapter_start_failed.pop(name, None)
        _agent._adapter_last_failure.pop(name, None)
        _agent._global_group_failures.pop(name, None)
        for tid in list(_agent._group_failures.keys()):
            _agent._group_failures[tid].pop(name, None)
        if _agent.active_groups and name in _agent.active_groups:
            _agent.active_groups.discard(name)
