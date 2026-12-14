"""tools_mixin.py — 工具注册、目录、死组检测、锁管理相关方法和常量。"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger("synapse_agent.agent_engine.tools")

class ToolCatalogService:
    """显式组合的工具目录、Schema 构建、死组检测与线程锁服务（依赖注入 agent）。"""

    SLOW_TOOL_HINT = {
        "directory_tree": "【慢工具警告】递归扫描整个目录树，目录大时可能很慢甚至超时——"
                          "单层查看请优先用 list_directory，确实需要递归树时再用本工具。",
        "search_files": "【慢工具警告】全盘/递归搜索文件，范围大时可能很慢——"
                        "请先确认目标目录，尽量缩小搜索范围。",
    }

    TOOL_USAGE_HINT = {}

    DEFAULT_ACTIVE_GROUPS = ()  # 所有扩展组与 MCP 默认仅目录可见，按会话调用 activate_tools 按需加载

    TRANSPORT_MARKERS = (
        "MCP request", "MCPRPCError", "超时", "Broken pipe", "ConnectionReset",
        "closed pipe", "I/O operation on closed", "EOF",
    )

    _TRANSPORT_HINTS = (
        "mcp request", "mcp rpc error", "rpc error", "transport closed", "transport has closed",
        "broken pipe", "connectionreset", "connection reset", "connection reset by peer",
        "connectionaborted", "connectionabortederror", "connection error",
        "closed pipe", "i/o operation on closed", "eof", "eof while",
        "timeout", "timed out", "read timeout", "write timeout", "socket timeout",
        "jsondecodeerror", "json decode error", "unterminated string", "expect value",
        "invalid json", "failed to decode", "unexpected end of data",
        "cannot connect", "connection refused",
    )

    _THREAD_LOCKS_MAX = 512

    def __init__(self, agent) -> None:
        self._agent = agent

    def _effective_include(self, thread_id: Optional[str] = None) -> Optional[set]:
        """计算当前会话有效工具组：全局常驻组 ∪ 本会话已激活组 - 故障下线组（None=全量）。"""
        _agent = self._agent
        _tgroups = getattr(_agent, "_thread_tool_groups", {})
        _lookup = thread_id
        if thread_id and ":sub:" in thread_id:
            _lookup = thread_id.rsplit(":sub:", 1)[0]
        base = _tgroups.get(_lookup, _agent.active_groups)
        if base is None:
            return None
        per_thread = getattr(_agent, "_thread_active_groups", {}).get(_lookup, set()) if _lookup else set()
        return (set(base) | set(per_thread)) - _agent._dead_groups(thread_id)

    def _catalog_prompt(self, thread_id: Optional[str] = None) -> str:
        """轻量工具目录：列出可按需激活的扩展组（MCP + image/skills/extra），不暴露 _legacy。"""
        _agent = self._agent
        include = self._effective_include(thread_id)
        active_map: Dict[str, List[str]] = {}
        avail_map: Dict[str, List[str]] = {}
        for s in _agent.registry.list_tools():
            if not s.source or s.source == "_legacy":
                continue
            if include is None or s.source in include:
                active_map.setdefault(s.source, []).append(s.name)
            else:
                avail_map.setdefault(s.source, []).append(s.name)
        lines: List[str] = []
        if active_map:
            lines.append("当前会话已激活扩展工具组：")
            for g in sorted(active_map):
                lines.append(f"- {g}: {', '.join(sorted(active_map[g]))}")
        if avail_map:
            lines.append("可按需激活工具组（需要时调用 activate_tools(group=...)，仅对当前会话生效）：")
            for g in sorted(avail_map):
                sample = ", ".join(sorted(avail_map[g])[:6])
                extra = f" 等共 {len(avail_map[g])} 个" if len(avail_map[g]) > 6 else ""
                lines.append(f"- {g} ({sample}{extra})")
        return "\n".join(lines)

    def _skill_directory(self) -> str:
        """技能目录预检（机制层技能意识）：把技能库目录注入首轮上下文。"""
        _agent = self._agent
        try:
            from app.services import skills_lib
            items = sorted(
                (s for s in skills_lib.list_skills()
                 if s.get("name") and s.get("name") != "find_skill"),
                key=lambda s: (s.get("name") or ""))
            if not items:
                return ""
            lines = [f"- {s['name']}：{str(s.get('description') or '')[:160]}" for s in items]
            return ("技能库（若任务命中某技能，先调用 activate_tools(group='skills') 再 load_skill 加载其完整指令）：\n"
                    + "\n".join(lines))
        except Exception:  # noqa: BLE001
            return ""

    def _dead_groups(self, thread_id: Optional[str] = None) -> set:
        """获取已下线的工具组：per-thread 隔离 + 全局维度取并集（任一达到阈值即视为下线）。"""
        _agent = self._agent
        def _collect(per: Dict[str, Dict[str, int]]) -> set:
            result = set()
            for tf in per.values():
                result.update(g for g, n in tf.items() if n >= 1)
            return result

        result = _collect(_agent._group_failures)
        result.update(g for g, n in _agent._global_group_failures.items() if n >= 1)
        return result

    @classmethod
    def _is_transport_failure(cls, error: Optional[str]) -> bool:
        """判断错误是否为传输层故障（区别于参数/业务错误）。"""
        if not error:
            return False
        e = str(error)
        if any(m in e for m in cls.TRANSPORT_MARKERS):
            return True
        low = e.lower()
        return any(h in low for h in cls._TRANSPORT_HINTS)

    def _build_tools(self, thread_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """本轮注入的工具列表：激活组完整 Schema + enable_tool_group 元工具。"""
        _agent = self._agent
        include = self._effective_include(thread_id)
        _cache_key = (id(_agent.registry), getattr(_agent.registry, "revision", 0), thread_id, frozenset(include) if include is not None else None)
        _cache = getattr(_agent, "_build_tools_cache", None)
        if _cache is None:
            _cache = {}
            _agent._build_tools_cache = _cache
        _cached = _cache.get(_cache_key)
        if _cached is not None:
            return _cached
        tools = _agent.registry.to_openapi_functions(include=include)
        for t in tools:
            name = t["function"]["name"]
            if name in _agent.SLOW_TOOL_HINT:
                t["function"]["description"] += _agent.SLOW_TOOL_HINT[name]
            if name in _agent.TOOL_USAGE_HINT:
                t["function"]["description"] += _agent.TOOL_USAGE_HINT[name]
        if include is not None:
            groups = sorted({
                s.source for s in _agent.registry.list_tools()
                if s.source and s.source != "_legacy"
            })
            if groups:
                tools.append({"type": "function", "function": {
                    "name": "activate_tools",
                    "description": "按需激活一个扩展工具组（MCP 服务器或 image/skills/extra 本地组），仅对当前会话生效。",
                    "parameters": {"type": "object", "properties": {
                        "group": {"type": "string", "enum": groups, "description": "要激活的工具组名"},
                    }, "required": ["group"]},
                }})
        if len(_cache) >= 256:
            _cache.clear()
        _cache[_cache_key] = tools
        return tools

    def _lock_for(self, thread_id: str) -> asyncio.Lock:
        """获取 thread 级并发锁（同一会话的 run/resume 串行化，防多线程 HTTP server 竞态）。"""
        _agent = self._agent
        lock = _agent._thread_locks.get(thread_id)
        if lock is None:
            if len(_agent._thread_locks) >= _agent._THREAD_LOCKS_MAX:
                for key in [k for k, v in _agent._thread_locks.items() if not v.locked() and not getattr(v, "_waiters", None)]:
                    _agent._thread_locks.pop(key, None)
                if len(_agent._thread_locks) >= _agent._THREAD_LOCKS_MAX:
                    logger.warning(
                        "[agent] _thread_locks 达上限 %d 且全部被占用，跳过本次淘汰",
                        _agent._THREAD_LOCKS_MAX)
            lock = asyncio.Lock()
            _agent._thread_locks[thread_id] = lock
        return lock
