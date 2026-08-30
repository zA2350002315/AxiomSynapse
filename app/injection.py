"""统一上下文注入管道：所有动态块声明（相关性， 生命周期），引擎一次调度。

背景（2026-08-28 重构）：llm_node 里 6 类动态块各自为政——检索是坏的
LIKE 兜底、经验/规则/计划无条件常驻广播，导致两个症状：该召回时召不回
（伪检索）、不该注入时乱注入（旧任务约束绑架新请求）。本模块把它们收编
为一条管线，llm_node 不再散落注入 if；**新增注入源 = 注册一个构建函数**。

不变量：
1. 相关性——参考类块（记忆 refs / 经验 / M3 召回）必须 relevance(q, 内容)>0
   才注入；通用约束类豁免（preference 是用户长期要求、rules 是通用纪律、
   hist_summary 本身就是早期上下文、M2 捷径是引擎固化路径而非原始记忆）。
2. 生命周期——plan 绑定发起请求（plan_origin）：新用户消息与计划内容
   无词项重叠（relevance==0）时归档，不再注入，防旧计划绑架新任务。
3. 遥测——所有块计入 tail_sizes，[tail_sizes] 日志可见每块体量。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from app import retrieval
from app.memory_store import TRUSTED_SOURCES

logger = logging.getLogger(__name__)


def _last_user_text(state) -> str:
    """当前请求的用户文本（本轮触发消息）。"""
    for m in reversed(state.messages or []):
        if m.get("role") == "user":
            return str(m.get("content") or "")
    return ""


def _plan_text(plan: Any) -> str:
    """计划块的可检索文本（goal + 工具建议拼接）。"""
    if not isinstance(plan, list):
        return ""
    parts = []
    for s in plan:
        if isinstance(s, dict):
            line = str(s.get("goal", ""))
            tool = str(s.get("tool", "") or "")
            if tool:
                line += f"（工具：{tool}）"
            parts.append(line)
        else:
            parts.append(str(s))
    return "\n".join(parts)


def _format_plan(plan: Any) -> str:
    txt = []
    for i, s in enumerate(plan):
        if isinstance(s, dict):
            line = str(s.get("goal", ""))
            tool = str(s.get("tool", "") or "")
            if tool:
                line += f"（建议工具：{tool}）"
        else:
            line = str(s)
        txt.append(f"{i+1}. {line}")
    return "执行计划（参考，按实际进展调整；优先用建议工具完成任务）：\n" + "\n".join(txt)


def _archive_plan(state, reason: str) -> None:
    """旧计划归档（保留最近 3 份供追溯），不再注入。"""
    plan = state.scratchpad.pop("plan", None)
    state.scratchpad.pop("plan_origin", None)
    state.scratchpad.pop("plan_incomplete", None)
    if plan:
        arch = state.scratchpad.setdefault("archived_plans", [])
        arch.append({"reason": reason, "plan": plan})
        del arch[:-3]


def _block_resume(agent, state, q: str) -> List[Tuple[str, str]]:
    """长程任务续跑块（④ 长任务闭环的恢复端）。

    本轮没有进行中的计划，但本会话存在未完结任务，且用户消息是续跑意图
    （"继续/接着/resume/下一步/continue"）或与该任务目标相关 → 把任务的剩余
    步骤**还原成引擎级 plan**（结构化 dict，plan 门的打勾/拦截随之恢复），
    并注入进度摘要。这样"继续"是真续跑：带着剩余步骤 + 一轮全新步数预算。
    """
    if state.scratchpad.get("plan") or state.scratchpad.get("_subgraph"):
        return []  # 本轮已有计划（或子图）→ 不续跑
    if not q:
        return []
    from app import tasks as _tasks

    task = _tasks.pending_task_for(state.thread_id)
    if not task:
        return []
    goal = str(task.get("goal") or "")
    low = q.strip().lower()
    intent = any(k in low for k in ("继续", "接着", "续跑", "下一步", "continue", "resume", "接着做", "接着跑"))
    if not intent and retrieval.relevance(q, goal or " ".join(task.get("plan") or [])) == 0.0:
        return []
    plan = _tasks.plan_from_task(task)
    if not plan:
        return [("resume", "[任务续跑] 剩余步骤为空，可用 task_done 收尾。")]
    state.scratchpad["plan"] = plan
    state.scratchpad["plan_origin"] = goal or q
    state.scratchpad["_resumed_task"] = task["id"]
    print(f"[resume:{state.thread_id[-8:]}] 续跑任务 {task['id']}："
          f"剩余 {len(plan)} 步（已完成 {task.get('done_steps')}）", flush=True)
    return [("resume", _tasks.resume_text(task["id"]))]


def _block_plan(agent, state, q: str) -> List[Tuple[str, str]]:
    """计划块（生命周期：绑定发起请求，无关新请求到来即归档）。"""
    plan = state.scratchpad.get("plan")
    if not (isinstance(plan, list) and plan):
        return []
    origin = str(state.scratchpad.get("plan_origin") or "")
    if q and origin and q != origin:
        if retrieval.relevance(q, _plan_text(plan)) == 0.0:
            _archive_plan(state, "新请求与计划无词项重叠")
            print("[pipeline] 旧计划已归档（新请求无关），不再注入", flush=True)
            return []
    return [("plan", _format_plan(plan))]


def _block_memory(agent, state, q: str) -> List[Tuple[str, str]]:
    """长期记忆块：preference 豁免（用户长期要求，通用约束）；fact/skill/todo
    走相关性优先检索（search：先 rel 后 score——top() 按 score 取候选会让
    新写入的低分相关记忆进不了池子，实测"最喜欢的数字"召回失败即此因）。"""
    memories = agent._memory.top(3, sources=TRUSTED_SOURCES,
                                 kinds=("preference",),
                                 include_related=2,
                                 related_depth=2)
    if q:
        refs = agent._memory.search(q, k=4, sources=TRUSTED_SOURCES,
                                    kinds=("fact", "skill", "todo"))
    else:
        refs = []
    if not memories and not refs:
        return []
    # 反馈闭环记账：注入进上下文的记忆才参与 used_memories 反馈（原逻辑保留）
    state.scratchpad["used_memories"] = ([m["id"] for m in memories]
                                         + [m["id"] for m in refs])
    parts = []
    if memories:
        parts.append("用户偏好（必须严格遵守，回答前先检查是否违反）：\n" + "\n".join(f"- {m['content']}" for m in memories))
    if refs:
        parts.append("长期记忆（供参考，需结合当下任务判断）：\n" + "\n".join(f"- [{m['kind']}] {m['content']}" for m in refs))
    if not parts:
        return []
    print(f"[memory:{state.thread_id[-8:]}] 注入偏好 {len(memories)} 条 + 相关记忆 {len(refs)} 条", flush=True)
    return [("memory", "\n\n".join(parts))]


def _block_hist_summary(agent, state, q: str, msgs: List[Dict[str, str]]) -> List[Tuple[str, str]]:
    """历史摘要块（早期上下文的替身，通用豁免；去重防与压缩注入重复）。"""
    hist_summary = state.scratchpad.get("history_summary")
    if not hist_summary:
        return []
    already = any("早期对话摘要" in str(m.get("content", "")) for m in msgs if m.get("role") == "system")
    if already:
        return []
    return [("hist_summary", "此前对话摘要（早期内容已被裁剪，以下是要点，供延续上下文）：\n" + hist_summary)]


def _block_experience(agent, state, q: str) -> List[Tuple[str, str]]:
    """经验块（技能/教训）：原为无条件广播 → 收编为相关性优先检索。"""
    if not q:
        return []
    exps = [m for m in agent._memory.search(q, k=4, kinds=("skill", "lesson"))
            if m.get("score", 0) >= 2.0]
    if not exps:
        return []
    exp_txt = "\n".join(f"- [{m['kind']}] {m['content']}" for m in exps)
    return [("experience", "过往经验（同类任务请遵守）：\n" + exp_txt)]


def _block_m2(agent, state, q: str) -> List[Tuple[str, str]]:
    """M2 捷径块（学习系统资产，引擎固化门槛 5 次/80% 兜底 → 豁免文本相关性；
    仅保留既有推理/代码类任务门控）。"""
    from app.graph_runtime import _m2_shortcut_content  # 延迟导入避免环
    content = _m2_shortcut_content(agent, q)
    if content:
        return [("m2_shortcut", content)]
    return []


def _block_m3(agent, state, q: str) -> List[Tuple[str, str]]:
    """M3 跨会话路径召回（首轮 + 相关性命中；rel>0 由检索底座保证）。"""
    if not agent.enable_synapse_routing:
        return []
    from app import synapses
    if not synapses.memory_enabled():
        return []
    if any(m.get("role") == "assistant" for m in state.messages):
        return []
    if not q:
        return []
    try:
        hits = agent._memory.search(q, k=4, sources=("synapse",))
        hits = [h for h in hits if h.get("kind") == "skill"]
        if hits:
            pp = hits[0]
            print(f"[synapse:M3] 注入 1 条跨会话历史路径提示（mem_id={pp.get('id')}）", flush=True)
            return [("m3_recall",
                     "历史相似任务路径（可参考，不必照搬）：\n- " + pp["content"])]
    except Exception as exc:  # noqa: BLE001
        logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
    return []


def _block_rules(agent, state, q: str) -> List[Tuple[str, str]]:
    """自我改进规则块（通用纪律，豁免）。"""
    rules_txt = agent._rules_text()
    if not rules_txt:
        return []
    try:
        from app import rules as rules_lib
        state.scratchpad["_rules_count"] = len(rules_lib.all_rules())
        print(f"[rules:{state.thread_id[-8:]}] 注入自我改进规则 {len(rules_lib.all_rules())} 条", flush=True)
    except Exception as exc:  # noqa: BLE001
        logger.debug("swallowed exception: %s: %s", type(exc).__name__, exc)
    return [("rules", rules_txt)]


# 块注册表：顺序即注入顺序（保持历史行为，动态块恒沉尾）。
# 新增注入源 = 在此注册一个 (name, build_fn)；不再改 llm_node。
BLOCKS = [
    ("memory", _block_memory),
    ("resume", _block_resume),  # 长程任务续跑（④ 长任务闭环）：本轮无计划时恢复剩余步骤
    ("plan", _block_plan),
    ("hist_summary", _block_hist_summary),
    ("experience", _block_experience),
    ("m2_shortcut", _block_m2),
    ("m3_recall", _block_m3),
    ("rules", _block_rules),
]


def apply_injections(agent, state, msgs: List[Dict[str, str]]) -> Dict[str, int]:
    """执行注入管线：把所有动态块按注册顺序追加到 msgs 末尾，返回 tail_sizes 遥测。"""
    tail_sizes: Dict[str, int] = {}
    q = _last_user_text(state)
    for name, fn in BLOCKS:
        try:
            if name == "hist_summary":
                parts = fn(agent, state, q, msgs)  # 需要检查 msgs 去重
            else:
                parts = fn(agent, state, q)
        except Exception as exc:  # noqa: BLE001 - 单块失败不阻塞其余注入
            logger.warning("[pipeline:%s] block %s failed: %s: %s",
                           state.thread_id[-8:], name, type(exc).__name__, exc)
            continue
        for bname, content in parts:
            msgs.append({"role": "system", "content": content})
            tail_sizes[bname] = len(content)
    return tail_sizes
