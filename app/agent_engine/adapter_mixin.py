"""agent_engine/adapter_mixin.py — 适配器敏感标记与死线重连。"""
from __future__ import annotations

import logging
import time
from typing import Dict, Optional

from app.mcp_adapter import MCPToolAdapter

logger = logging.getLogger("synapse_agent.agent_engine")



class AdapterMixin:
    def _apply_adapter_sensitive(self, adapter: "MCPToolAdapter") -> set:
        """把 adapter 在 mcp.json 声明的敏感工具并入审批名单（2026-09-11 Bug4）。

        自定义 MCP 的写操作工具不在硬编码 DEFAULT_SENSITIVE 内；adapter
        register_to_synapse 后 sensitive_applied 为实际注册成功且被标记的名字。
        start / 热挂载 / 重连三条注册路径统一经此生效，前端工具清单的
        sensitive/needs_approval 随之自动反映。
        """
        applied = set(getattr(adapter, "sensitive_applied", None) or set())
        if applied:
            self.sensitive |= applied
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
        now = time.time()
        candidates: Dict[str, MCPToolAdapter] = {}
        for source in self._dead_groups():
            a = self._adapter_by_source.get(source)
            if a is not None:
                candidates[source] = a
        candidates.update(self._adapter_start_failed)
        if not candidates:
            return
        for source, adapter in candidates.items():
            if sources is not None and source not in sources:
                continue
            if source in self._adapter_reconnecting:
                continue  # 另一会话的 run 正在重连该 adapter
            last_fail = self._adapter_last_failure.get(source, 0)
            if now - last_fail < 30:
                continue  # too soon, wait for next round
            self._adapter_last_failure[source] = now  # throttle: mark attempt time
            self._adapter_reconnecting.add(source)
            try:
                # 旧工具名以注册表实际归属为准（reconnect 后 adapter._tools 已是新清单）
                old_names = [s.name for s in self.registry.list_tools() if s.source == source]
                ok = await adapter.reconnect()
                if not ok:
                    continue
                for tname in old_names:
                    try:
                        self.registry.unregister(tname)
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    adapter.register_to_synapse(self.registry)
                    self._apply_adapter_sensitive(adapter)
                except Exception as _e:  # noqa: BLE001
                    logger.warning(f"[mcp] re-register failed after reconnect ({source}): {_e}")
                    continue
                # 恢复成功：转入活动映射，清除失败计数（per-thread + 全局）与节流时间戳
                self._adapter_by_source[source] = adapter
                self._adapter_start_failed.pop(source, None)
                if adapter not in self._adapters:
                    self._adapters.append(adapter)
                self._adapter_last_failure.pop(source, None)
                self._global_group_failures.pop(source, None)
                for tid in list(self._group_failures.keys()):
                    self._group_failures[tid].pop(source, None)
                logger.info(f"[mcp] adapter '{source}' recovered, tools re-registered")
            finally:
                self._adapter_reconnecting.discard(source)

