"""路由前置匹配器（Agent 即编译器）。"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

logger = __import__("logging").getLogger("synapse.program.router")

class ProgramRouter:
    @staticmethod
    def resolve_explicit(token: str, programs: Iterable[Any]) -> Optional[str]:
        """解析 ``@program <token>``：优先精确匹配 id，再匹配可读能力名/任务名。"""
        needle = (token or "").strip()
        if not needle:
            return None
        items = list(programs)
        for p in items:
            if getattr(p, "id", None) == needle:
                return needle
        low = needle.lower()
        exact_name: List[str] = []
        prefix_name: List[str] = []
        for p in items:
            pid = getattr(p, "id", None)
            if not pid:
                continue
            cap = str(getattr(p, "capability", "") or "").strip()
            task_desc = str(((getattr(p, "task", None) or {}).get("description")) or "").strip()
            names = [n for n in (cap, task_desc) if n]
            if any(n.lower() == low for n in names):
                exact_name.append(pid)
            elif any(low in n.lower() for n in names):
                prefix_name.append(pid)
        if len(exact_name) == 1:
            return exact_name[0]
        if len(prefix_name) == 1:
            return prefix_name[0]
        return needle

    @staticmethod
    def decide(message: str, programs: Iterable[Any]) -> Optional[str]:
        """路由总决策：先识别显式 ``@program <id或名称>`` 指令，否则按 match 规则匹配。"""
        msg = (message or "").strip()
        if msg.startswith("@program "):
            tail = msg[len("@program "):].strip()
            if tail:
                items = list(programs)
                return ProgramRouter.resolve_explicit(tail.split()[0], items)
        return ProgramRouter.match(message, programs)

    @staticmethod
    def match(message: str, programs: Iterable[Any]) -> Optional[str]:
        """返回应路由的程序 id；无命中返回 None。"""
        msg = (message or "").strip()
        if not msg:
            return None
        consultation = bool(re.search(
            r"不要|不用|不需要|别再|解释|什么意思|区别|^\s*(?:explain|do not|don't)\b", msg, re.I))
        low = msg.lower()
        best_id: Optional[str] = None
        best_score = -1
        for p in programs:
            if getattr(p, "input_schema", None):
                continue  # The main loop must bind this task's inputs before calling.
            mm = getattr(p, "match", None)
            if not mm:
                continue
            exact = getattr(mm, "exact", None)
            if exact:
                if msg == exact.strip():
                    return getattr(p, "id", None)
                continue
            if consultation:
                continue
            score = 0
            hit = False
            rx = getattr(mm, "regex", None)
            if rx:
                try:
                    if re.search(rx, msg):
                        hit = True
                        score += 10
                except Exception:  # noqa: BLE001 - 非法正则忽略，不阻断匹配
                    pass
            for kw in getattr(mm, "keywords", []) or []:
                if kw and kw.lower() in low:
                    hit = True
                    score += 1
            if not hit:
                continue
            score += int(getattr(mm, "priority", 0) or 0)
            if score > best_score:
                best_score = score
                best_id = getattr(p, "id", None)
        return best_id

    @staticmethod
    def describe(programs: Iterable[Any]) -> List[Dict[str, Any]]:
        """列出各程序的命中规则摘要（调试/前端展示用）。"""
        out: List[Dict[str, Any]] = []
        for p in programs:
            mm = getattr(p, "match", None)
            out.append({
                "id": getattr(p, "id", None),
                "keywords": (mm.keywords if mm else []),
                "regex": (mm.regex if mm else None),
                "priority": (mm.priority if mm else 0),
            })
        return out
