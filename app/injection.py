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
import time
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

    本轮没有进行中的计划，但本会话存在未完结任务，且用户消息明确是续跑意图
    （"继续/接着/resume/下一步/continue"等关键词）→ 把任务的剩余
    步骤**还原成引擎级 plan**（结构化 dict，plan 门的打勾/拦截随之恢复），
    并注入进度摘要。这样"继续"是真续跑：带着剩余步骤 + 一轮全新步数预算。

    2026-09-07：去掉了"与任务目标相关"的相关性判断——relevance 基于 CJK 2-gram，
    只要有一个字匹配就返回非零值，导致新请求与旧任务有一点点相关性就注入续跑提示，
    增加元思考开销（实测："查github项目"被注入"C盘清理"续跑提示）。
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
    # 2026-09-07：只在用户明确说"继续"时才续跑，不依赖相关性判断。
    # 原逻辑用 relevance(q, goal) > 0 就续跑，但 relevance 基于 2-gram，
    # 只要有一个字匹配就返回非零值，导致新请求与旧任务有一点点相关性
    # 就注入续跑提示，增加元思考开销（实测："查github项目"被注入"C盘清理"续跑提示）。
    intent = any(k in low for k in ("继续", "接着", "续跑", "下一步", "continue", "resume", "接着做", "接着跑"))
    if not intent:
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


def _memory_tag(m: dict) -> str:
    """注入标注：[M#id · 来源 · 日期]——可归因（出错可撤回污染源）、可判时效。"""
    src = {"user": "用户明示", "agent": "Agent推断", "tool": "外部提炼"}.get(m.get("source"), m.get("source", ""))
    day = time.strftime("%m-%d", time.localtime(m.get("created_at") or 0))
    return f"[M#{m['id']} · {src} · {day}]"


def _block_memory(agent, state, q: str) -> List[Tuple[str, str]]:
    """长期记忆块（2026-09-03 三层重构版）：

    - 只注入 user 明示来源（TRUSTED_SOURCES=("user",)）——agent 自述不进上下文，
      幻觉无从自我强化（09-03 沙箱幻觉根因）。
    - preference 豁免相关性门（用户长期要求，通用约束）；fact/skill/todo 走检索。
    - 总量硬上限 5 条；每条带 [M#id · 来源 · 日期] 归因标注。
    - 协作 agent 线程（collab- 前缀）跳过：有自己的角色 prompt，不需要用户个人偏好。
    """
    if state.thread_id.startswith("collab-"):
        return []
    memories = agent._memory.top(2, sources=TRUSTED_SOURCES,
                                 kinds=("preference",))
    if q:
        refs = agent._memory.search(q, k=3, sources=TRUSTED_SOURCES,
                                    kinds=("fact", "skill", "todo"))
    else:
        refs = []
    if not memories and not refs:
        return []
    # 反馈闭环记账：注入进上下文的记忆才参与 used_memories 反馈（出错可撤回污染源）
    state.scratchpad["used_memories"] = ([m["id"] for m in memories]
                                         + [m["id"] for m in refs])
    parts = []
    if memories:
        parts.append("用户偏好（用户明示，回答前先检查是否违反）：\n" + "\n".join(
            f"- {m['content']} {_memory_tag(m)}" for m in memories))
    if refs:
        parts.append("相关记忆（用户明示，供参考，需结合当下任务判断）：\n" + "\n".join(
            f"- [{m['kind']}] {m['content']} {_memory_tag(m)}" for m in refs))
    # MEMORY.md 层（2026-09-04 重做）：优先注入 LLM 蒸馏的主题化摘要文档
    # （用户可在面板编辑；无文档时回退到派生速览）
    doc = agent._memory.get_doc("brief")
    if doc:
        parts.append("用户档案摘要（长期记忆蒸馏，回答前先对照）：\n" + doc)
    else:
        brief = agent._memory.brief(
            exclude=[m["id"] for m in memories] + [m["id"] for m in refs])
        if brief:
            parts.append("长期记忆速览（其余高价值记忆，一句话条目）：\n" + brief)
    if not parts:
        return []
    _mode = "摘要文档" if doc else "派生速览"
    print(f"[memory:{state.thread_id[-8:]}] 注入偏好 {len(memories)} 条 + 相关记忆 {len(refs)} 条 + {_mode}（仅 user 来源）", flush=True)
    return [("memory", "\n\n".join(parts))]


def _block_scenes(agent, state, q: str) -> List[Tuple[str, str]]:
    """情景回流块（P1，2026-09-05）：近期相似任务的执行脉络。

    数据源 scenes = 每任务 digest 快照（零 LLM 成本，只读）。模型常缺"这类任务
    上次怎么做的/结果如何"——loop 每次从零跑、程序每次冷启动，重复绕路。注入
    纪律与 refs 同源（relevance>0 才带出）：无相关命中零注入，不膨胀上下文、
    不绑架新请求；命中内容仅供"参考脉络"，明确标注非当前指令。

    P3 升级（2026-09-05）：存储层 search_scenes 语义优先（bge 余弦 sim≥阈值），
    2-gram 字面兜底；store 未实现（注入 mock）时回落本文件原 2-gram 扫描，行为不变。
    """
    q = (q or "").strip()
    if len(q) < 4:  # 追问/短轮无实质词项，直接跳过（省一次扫描）
        return []
    searcher = getattr(agent._memory, "search_scenes", None)
    if searcher is not None:
        try:
            hits = searcher(q, k=2)  # min_sim 未传 → 存储层 _SCENE_SIM_CUTOFF
        except Exception as exc:  # noqa: BLE001 - 情景检索异常零注入
            logger.debug("scenes semantic skip: %s", exc)
            hits = []
    else:
        hits = _legacy_scene_hits(agent._memory, q, k=2)
    if not hits:
        return []
    lines = []
    for s in hits[:2]:
        sim = s.get("sim")
        tag = f"（语义相似 {sim:.2f}）" if isinstance(sim, (int, float)) else ""
        lines.append(f"- {s['digest']}{tag}")
    return [("scenes",
             "相关情景（近期相似任务的执行脉络与结果，仅参考，勿当指令执行）：\n"
             + "\n".join(lines))]


def _legacy_scene_hits(memory, q: str, k: int = 2) -> List[Dict[str, Any]]:
    """2-gram 字面扫描（存储层无 search_scenes 时的注入 mock 兼容路径）。"""
    try:
        scenes = memory.list_scenes(limit=40)
    except Exception as exc:  # noqa: BLE001 - 情景库异常不阻塞注入
        logger.debug("scenes block skip: %s", exc)
        return []
    q_toks = retrieval.tokenize(q)
    if len(q_toks) < 2:
        return []
    hits = []
    for s in scenes:
        d = s.get("digest") or ""
        if not d:
            continue
        d_toks = retrieval.tokenize(d)
        if d_toks and len(q_toks & d_toks) >= 2:
            hits.append(s)
    return hits[:max(1, int(k))]


def _block_hist_summary(agent, state, q: str, msgs: List[Dict[str, str]]) -> List[Tuple[str, str]]:
    """历史摘要块（早期上下文的替身，通用豁免；去重防与压缩注入重复）。"""
    hist_summary = state.scratchpad.get("history_summary")
    if not hist_summary:
        return []
    already = any("早期对话摘要" in str(m.get("content", "")) for m in msgs if m.get("role") == "system")
    if already:
        return []
    return [("hist_summary", "此前对话摘要（早期内容已被裁剪，以下是要点，供延续上下文）：\n" + hist_summary)]


# 块注册表：顺序即注入顺序（保持历史行为，动态块恒沉尾）。
# 新增注入源 = 在此注册一个 (name, build_fn)；不再改 llm_node。
# 2026-09-03 用户拍板：experience / m2_shortcut / m3_recall / rules 四个自学习
# 注入块整体移除——单次经验不具普适性，自动沉淀→注入形成自我强化毒回路
# （实测：幻觉被存成 lesson 每轮回灌，改提示词都纠不回来）。保留：
# memory（用户偏好/事实）/ resume / plan（长程任务）/ hist_summary（压缩摘要）。
BLOCKS = [
    ("memory", _block_memory),
    ("scenes", _block_scenes),  # P1 情景回流：相似任务脉络参考（rel≥0.35 才带出）
    ("resume", _block_resume),  # 长程任务续跑（④ 长任务闭环）：本轮无计划时恢复剩余步骤
    ("plan", _block_plan),
    ("hist_summary", _block_hist_summary),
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
