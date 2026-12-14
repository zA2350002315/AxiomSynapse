"""tools_mixin.py — 工具注册、目录、死组检测、锁管理相关方法和常量。

从 agent_engine.py 拆分，包含 6 个方法 + 7 个类常量：
- 工具目录（_catalog_prompt / _skill_directory）
- 死组检测（_dead_groups / _is_transport_failure）
- 工具构建（_build_tools）
- 线程锁管理（_lock_for）
- 类常量（SLOW_TOOL_HINT / TOOL_USAGE_HINT / DEFAULT_ACTIVE_GROUPS / TRANSPORT_MARKERS / _TRANSPORT_HINTS / _THREAD_LOCKS_MAX）
"""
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

    TOOL_USAGE_HINT = {
        "scan_disk_junk": "（磁盘垃圾/清理类需求【首选】：只读统计 Temp、Windows 更新缓存、浏览器缓存、回收站等真实大小，快速、无需管理员、不会因权限放弃。先用它拿到每项大小与可清理合计再报方案；删除必须另行确认）",
        "powershell": "（磁盘/目录大小统计：常见垃圾目录优先用 scan_disk_junk；确需自定义统计时控制范围避免超时——先看单目录再逐层下钻，"
                      "不要一次性扫全盘）",
        "code_exec": "（磁盘/目录大小统计：常见垃圾目录优先用 scan_disk_junk；沙箱环境变量被裁剪，"
                     "且 Python 递归遍历大目录慢，不建议自行递归统计）",
    }

    DEFAULT_ACTIVE_GROUPS = ("local",)  # filesystem MCP 已由内建 write_file/move_file/read_file 等替代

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

    def _catalog_prompt(self, thread_id: Optional[str] = None) -> str:
        """轻量工具目录：只列出**当前已激活**组下的工具名（按线程级覆盖生效）。

        历史上此处全量列出 100+ 未激活工具名，弱模型选择困难且可能误调未注入工具。
        改为只列 active_groups 内的工具；未激活组的发现路径保留在：
          ① system prompt 第二节列出按需组类别；
          ② enable_tool_group 元工具的 group enum 仍枚举全部组名。
        故能力无损。active_groups=None（用户选全量注入）时退回全量列出。
        """
        _agent = self._agent
        # 线程级覆盖优先（与 _build_tools 同构：协作多智能体/子线程收窄工具面）。
        _tgroups = getattr(_agent, "_thread_tool_groups", {})
        _lookup = thread_id
        if thread_id and ":sub:" in thread_id:
            _lookup = thread_id.rsplit(":sub:", 1)[0]
        include = _tgroups.get(_lookup, _agent.active_groups)
        groups: Dict[str, List[str]] = {}
        for s in _agent.registry.list_tools():
            if not s.source:
                continue
            # include=None = 全量注入语义；否则只收已激活组的工具
            if include is not None and s.source not in include:
                continue
            groups.setdefault(s.source, []).append(s.name)
        if not groups:
            return ""
        lines = ["可用工具组（如需使用未列出组的工具，请先调用 enable_tool_group 激活该组）："]
        for g in sorted(groups):
            tools = sorted(groups[g])
            lines.append(f"- {g}: {', '.join(tools)}")
        return "\n".join(lines)

    def _skill_directory(self) -> str:
        """技能目录预检（机制层技能意识）：把技能库目录注入首轮上下文。

        模型默认不主动 find_skill——它不知道库里有什么。目录给先验，
        命中任务用途即引导 find_skill → load_skill（从"模型自觉"变"机制行为"）。
        零 LLM 调用；技能库有生命周期（上限/闲置淘汰），不会无限膨胀。
        """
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
            return ("技能库（当前可用技能。若当前任务命中某技能用途，请先 find_skill 检索确认，"
                    "再 load_skill 加载其完整指令，严格按技能流程执行；不要凭印象编造技能内容）：\n"
                    + "\n".join(lines))
        except Exception:  # noqa: BLE001
            return ""

    def _dead_groups(self, thread_id: Optional[str] = None) -> set:
        """获取已下线的工具组：per-thread 隔离 + 全局维度取并集（任一达到阈值即视为下线）。

        全局维度意义：MCP server 是**全局共享**的物理资源。若只按 per-thread 各自计 2 次，
        则 N 个会话要 N×2 次失败才全部下线，期间全是空转重试。
        """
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
        """本轮注入的工具列表：激活组完整 Schema + enable_tool_group 元工具。

        恒注入全量（schema 已在出口瘦身，~8k token/轮）。重工具（SLOW_TOOL_HINT）
        可见但警告——不硬过滤，而是在描述里加"很慢，谨慎使用"警告，模型能看到
        但会谨慎选择，避免大目录递归扫描卡死会话。
        未设 active_groups 时挂 enable_tool_group 元工具，模型按需自激活扩展组。

        2026-09-22 性能优化：节点内缓存——同一 (thread_id, active_groups, dead_groups)
        组合下直接返回缓存，避免每节点 4~5 次全量排序+递归 schema 重建。
        active_groups 变化（enable_tool_group / 无损兜底自动激活）时 key 变化自动失效。
        """
        _agent = self._agent
        # 线程级覆盖优先（协作多智能体按角色收窄），未设则走全局 active_groups。
        # planner 子线程格式 "<parent>:sub:<id>"，需回溯父线程的过滤设置。
        _tgroups = getattr(_agent, "_thread_tool_groups", {})
        _lookup = thread_id
        if thread_id and ":sub:" in thread_id:
            _lookup = thread_id.rsplit(":sub:", 1)[0]
        include = _tgroups.get(_lookup, _agent.active_groups)
        if include is not None:
            include = set(include) - _agent._dead_groups(thread_id)  # 传输故障组自动下线
        # 缓存键：thread_id + include（frozenset 或 None）
        _cache_key = (id(_agent.registry), getattr(_agent.registry, "revision", 0), thread_id, frozenset(include) if include is not None else None)
        _cache = getattr(_agent, "_build_tools_cache", None)
        if _cache is None:
            _cache = {}
            _agent._build_tools_cache = _cache
        _cached = _cache.get(_cache_key)
        if _cached is not None:
            return _cached
        tools = _agent.registry.to_openapi_functions(include=include)
        # 2026-09-07：SLOW_TOOL_HINT 从硬过滤改为"可见但警告"模式
        # 不再剔除慢工具，而是在描述里加警告，模型能看到但会谨慎选择
        for t in tools:
            name = t["function"]["name"]
            if name in _agent.SLOW_TOOL_HINT:
                t["function"]["description"] += _agent.SLOW_TOOL_HINT[name]
            # 使用线索（只补描述，不剔除工具）
            if name in _agent.TOOL_USAGE_HINT:
                t["function"]["description"] += _agent.TOOL_USAGE_HINT[name]
        if _agent.active_groups is not None:
            groups = sorted({s.source for s in _agent.registry.list_tools() if s.source})
            tools.append({"type": "function", "function": {
                "name": "enable_tool_group",
                "description": "激活一个工具组后，即可在该会话中调用该组的全部工具。",
                "parameters": {"type": "object", "properties": {
                    "group": {"type": "string", "enum": groups, "description": "要激活的工具组名"},
                }, "required": ["group"]},
            }})
        if len(_cache) >= 256:
            _cache.clear()
        _cache[_cache_key] = tools
        return tools

    def _lock_for(self, thread_id: str) -> asyncio.Lock:
        """获取 thread 级并发锁（同一会话的 run/resume 串行化，防多线程 HTTP server 竞态）。

        锁按 thread_id 缓存，长跑服务会累积海量 thread_id —— 只增不减即内存泄漏。
        故设上限：超限时仅回收既未被持有、也没有等待者的锁。唤醒等待者到其
        重新持锁之间 locked() 仍可能为 False，不能在此间隙回收。全部被占用则跳过淘汰，
        宁可短暂超限也不破坏互斥语义。
        """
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
