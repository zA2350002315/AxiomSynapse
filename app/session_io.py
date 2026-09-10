"""session_io.py — 会话与历史 IO（从 agent_engine.py 解耦）。

包含消息清理 / 滑窗 / 摘要压缩（纯函数或接受 agent 引用）、会话恢复 / 淘汰 / 落盘。
原 ToolAgent 方法改造为模块级函数：纯函数去掉 self；依赖 agent 状态的改为首参 agent。
"""
from __future__ import annotations

import asyncio
import json
import time
import logging
from typing import Any, Dict, List, Optional

from synapse_agent import SynapseState
from synapse_agent.llm import _REASONING_FALLBACK  # 推理模型工具轮 reasoning 回传占位（与 llm.normalize_input 同源）
from app.tools_builtin import estimate_tokens, SUMMARY_PROMPT

logger = logging.getLogger("synapse_agent.session_io")


def repair_tool_pairs(msgs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """返回新的消息列表，强制 function-calling 配对不变量（发给 LLM 前的最后护栏）。

    规则（对齐 OpenAI / DeepSeek tool_calls 协议）：

    - 每个 ``assistant(tool_calls)`` 必须紧跟其**全部** ``tool_call_id`` 对应的
      ``tool`` 消息；若缺失/部分缺失，则**剥离该 assistant 的 tool_calls**
      （降级为普通 assistant 轮，保留内容），避免触发
      ``400 invalid_request_error: assistant message with 'tool_calls' must be
      followed by tool messages``。剥离后该历史轮不再要求工具响应，任务靠
      ``scratchpad`` 里保留的待执行调用继续推进。
    - 每个 ``tool`` 消息必须紧跟在其 ``assistant(tool_calls)`` 之后；孤立的
      ``tool`` 消息（其 assistant 已被剥离/丢弃）直接删除。

    典型产生不配对历史的场景：并行工具调用 + 审批/中断恢复（半配对：
    ``assistant(tool_calls=[A,B,C])`` 后只跟部分 ``tool`` 响应）、
    ``maybe_compress_budget`` 的 keep/droppable 边界切分、用户点击停止的残留。
    ``sanitize_messages`` 与本函数共用同一修复逻辑。
    """
    out: List[Dict[str, Any]] = []
    n = len(msgs)
    i = 0
    while i < n:
        m = msgs[i]
        if m.get("role") == "assistant" and m.get("tool_calls"):
            ids = [t.get("id") for t in m["tool_calls"]
                   if isinstance(t, dict) and t.get("id")]
            seen: set = set()
            matched: List[Dict[str, Any]] = []
            j = i + 1
            # 收集紧接着的、tool_call_id 命中且未重复匹配的 tool 消息
            while j < n and msgs[j].get("role") == "tool" and len(matched) < len(ids):
                cid = msgs[j].get("tool_call_id")
                if ids and cid in set(ids) and cid not in seen:
                    seen.add(cid)
                    matched.append(msgs[j])
                j += 1
            if ids and len(matched) == len(ids):
                out.append(m)
                out.extend(matched)
            else:
                # 配对不完整：剥离 tool_calls，保留为普通 assistant 轮（避免 400）；
                # 不完整的 tool 消息（孤立）不再追加。
                # ⚠️ reasoning 回传义务必须保留：该消息在 thinking 模式历史上是工具轮，
                # DeepSeek 等要求后续请求仍带 reasoning_content（否则 400
                # "reasoning_content in the thinking mode must be passed back"）。
                # 剥离 tool_calls 后 normalize_input 无法再识别它为工具轮补占位，
                # 故此处显式补上（原值优先，缺失用占位）。
                m2 = dict(m)
                m2.pop("tool_calls", None)
                m2.setdefault("reasoning_content", _REASONING_FALLBACK)
                if not m2.get("content"):
                    m2["content"] = ""
                out.append(m2)
            i = j
        elif m.get("role") == "tool":
            # 孤立 tool 消息（前一条不是已配对的 assistant）→ 丢弃
            i += 1
        else:
            out.append(m)
            i += 1
    return out


# 内存会话上限（LRU 语义）：超出删除最旧会话。会话已由 SQLite 持久化，
# 清理内存副本不影响重启恢复，仅防止长期运行 sessions dict 无限增长。
_MAX_SESSIONS = 200


def sanitize_messages(state: SynapseState) -> None:
    """清理消息历史中孤立的 assistant(tool_calls) / tool 消息。

    用户点击"停止"可能在 tool_node 执行前切断，导致 assistant(tool_calls)
    后无对应 tool 响应；直接喂给 LLM 会触发 400 invalid_request_error。
    function calling 协议要求严格配对（含并行调用：assistant 声明 N 个
    tool_calls，其后必须连续 N 条按序匹配的 tool 消息），因此全量扫描并
    删除所有未配对消息。
    """
    msgs = state.messages
    keep = set()
    i = 0
    while i < len(msgs):
        m = msgs[i]
        if m.get("role") == "assistant" and m.get("tool_calls"):
            tcs = m["tool_calls"]
            n = len(tcs)
            j = i + 1
            matched = 0
            while j < len(msgs) and msgs[j].get("role") == "tool" and matched < n:
                # 空 id 不可配对（否则 ""=="" 误判匹配并经发送边界发往 provider 触发 400）
                _aid = tcs[matched].get("id")
                if _aid and msgs[j].get("tool_call_id") == _aid:
                    matched += 1
                j += 1
            if matched == n:
                # 完整配对块（assistant + 全部 tool 响应）整体保留
                keep.update(range(i, j))
                i = j
            else:
                i += 1  # 孤立/部分配对的 assistant(tool_calls) → 丢弃
        else:
            i += 1
    # 重建：保留配对块 + 所有非配对型消息（user/system/普通文本 assistant）；
    # 只有 tool 消息与 assistant(tool_calls) 必须命中配对块（否则孤立删除）
    msgs[:] = [m for idx, m in enumerate(msgs)
               if idx in keep
               or (m.get("role") != "tool"
                   and not (m.get("role") == "assistant" and m.get("tool_calls")))]



def seal_orphan_user(state: SynapseState) -> None:
    """新轮次入队前收尾"孤儿 user"（2026-09-06 机制层防线）。

    上一轮中断/崩溃（deque 序列化崩、服务商 400、手动停止等）可能让 user 消息
    已落 checkpoint 而 assistant 回复未产出。此时直接 append 新 user 会让两条
    user 消息相邻，模型把旧请求当本轮待办一起处理——实测：C盘清理 user 与
    加密货币 user 相邻 → 模型"两件事我并行处理"，用户体感"发一次请求附带之前
    请求的问题"。

    处理：插入一条中断收尾占位把新旧请求语义隔离（旧请求非本轮待办）。绝不
    删除孤儿 user——可能含重要指令且已被部分执行。
    """
    msgs = state.messages
    # 跳过尾部 tool 消息（sanitize 已清孤立 tool，此处仅防御性跳过乱序残留）
    i = len(msgs) - 1
    while i >= 0 and msgs[i].get("role") == "tool":
        i -= 1
    if i < 0 or msgs[i].get("role") != "user":
        return  # 尾部是 assistant（上轮已正常回复）或空历史 → 无需处理
    msgs.append({"role": "assistant",
                 "content": "[上一条请求在上轮执行中中断、未及生成回复；"
                            "本消息起只处理你的最新请求。]"})


_SLIM_MARK = "[工具输出已精简"
_SLIM_KEEP = 120       # 占位符里保留的前缀字符数
_SLIM_LIMIT = 400      # 超过此长度的历史工具输出才值得精简


def _slim_stale_tools(anchor: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """锚区陈旧工具输出一次性精简（2026-09-04，缺口2）。

    Anthropic harness 实验：清理历史里的旧工具原始输出 +39% 性能。锚区（最老
    12 轮）的工具输出永不参与裁剪，大输出会无限期占用上下文与注意力。这里把
    超过 _SLIM_LIMIT 的锚区 tool 消息替换为短占位（保留配对与开头线索）；
    占位本身幂等（带标记不重复处理）。锚前缀仅在首次精简时分叉一次，
    之后重新稳定，缓存仍命中。
    """
    changed = False
    for m in anchor:
        if m.get("role") != "tool":
            continue
        c = str(m.get("content") or "")
        if len(c) <= _SLIM_LIMIT or c.startswith(_SLIM_MARK):
            continue
        m["content"] = (f"{_SLIM_MARK}，关键信息已入摘要] "
                        f"{c[:_SLIM_KEEP]}…（原 {len(c)} 字符）")
        changed = True
    return anchor if changed else anchor


def trim_history(state: SynapseState, anchor_turns: int = 12,
                 recent_turns: int = 8) -> List[Dict[str, Any]]:
    """稳定锚裁剪：冻结最老 ``anchor_turns`` 轮作为缓存锚（头部分叉仅限陈旧
    工具输出幂等精简，见下），只压缩中间段（锚与最近窗口之间），丢掉的
    middle 返回供摘要压缩。

    这样 ``system + 目录 + 锚头`` 形成连续稳定前缀，prompt-cache 命中率大幅提升
    （头部不再因滑窗丢最老而前移、把前缀从最老处分叉）。锚与最近窗口之外的
    配对清理保证不出现孤立 ``assistant(tool_calls)`` / ``tool`` 消息（否则 DeepSeek 报 400）。

    返回被裁掉的中间消息（不含边界配对清理部分），供 compress_history 摘要。

    2026-09-06（缓存命中率诊断）：未超裁剪阈值时不再裸返回——锚区陈旧工具
    输出精简（``_slim_stale_tools``）与条数无关：巨型 tool 载荷下「条数少≠体积
    小」（实测 34 条历史含 15 条 4~14k 字符 tool 输出，总 76k 字符 ≈ 预算 3 倍），
    若精简随条数闸门一并休眠，体积将失去唯一约束、每步冷启动全损膨胀、命中率
    被数学压死。折叠只缩 content、不动条数/配对/角色，幂等只分叉一次后重稳。
    """
    msgs = state.messages
    anchor_n = anchor_turns * 2
    recent_n = recent_turns * 2
    if len(msgs) <= anchor_n + recent_n:
        # 未超阈值：全量历史保留（头部稳定）→ 高命中，不裁中间段；
        # 但对最近窗口之外的老历史仍做陈旧工具输出精简（体积防线，幂等）。
        stale_zone = msgs[:max(0, len(msgs) - recent_n)]
        if stale_zone:
            _slim_stale_tools(stale_zone)  # 原地折叠（浅拷贝共享 dict 引用）
        return []
    middle = list(msgs[anchor_n: len(msgs) - recent_n])
    anchor = list(msgs[:anchor_n])
    recent = list(msgs[-recent_n:])
    # 锚尾孤立 assistant(tool_calls)：其 tool 落进 middle 被丢弃 → 剥离
    while anchor and anchor[-1].get("role") == "assistant" and anchor[-1].get("tool_calls"):
        anchor.pop()
    # 最近窗口头若为孤立 tool（其 assistant 在 middle 被丢）→ 剥离
    while recent and recent[0].get("role") == "tool":
        recent.pop(0)
    # 最近窗口头若为孤立 assistant(tool_calls)（其 tool 不在 recent 内）→ 剥离
    while (recent and recent[0].get("role") == "assistant"
           and recent[0].get("tool_calls")):
        _tcid = recent[0]["tool_calls"][0].get("id")
        if _tcid and any(m.get("role") == "tool" and m.get("tool_call_id") == _tcid
                         for m in recent[1:]):
            break  # tool 在本窗口内，配对有效，保留
        recent.pop(0)
    # 最近窗口**尾**若为孤立 assistant(tool_calls)（其 tool 响应落在 middle 被丢弃）→
    # 剥离。2026-08-28 修复：此前只剥头部不剥尾部，reject/中断残留的孤儿调用会留在
    # 历史末尾，喂给 DeepSeek thinking 模式即 400（unpaired tool_calls）。
    while (recent and recent[-1].get("role") == "assistant"
           and recent[-1].get("tool_calls")):
        _tcid = recent[-1]["tool_calls"][0].get("id")
        if _tcid and any(m.get("role") == "tool" and m.get("tool_call_id") == _tcid
                         for m in recent[:-1]):
            break  # tool 在本窗口内，配对有效，保留
        recent.pop()
    anchor = _slim_stale_tools(anchor)
    state.messages = anchor + recent
    return middle


async def compress_history(agent, state: SynapseState, dropped: List[Dict[str, Any]]) -> str:
    """把被裁掉的对话片段与旧摘要合并，压缩成一份新摘要（≤600 字）存 scratchpad。

    失败时保留旧摘要（不影响主流程）。每次裁剪触发一次 LLM 调用（~1-3k token），
    换取后续每轮省下的数万 token 与信息连续性。
    """
    old = state.scratchpad.get("history_summary", "")
    frag = "\n".join(
        f"[{m.get('role')}] {str(m.get('content') or '')[:200]}"
        for m in dropped[-40:]
    )[:4000]
    if not frag.strip():
        return old
    if old:
        prompt = (
            f"【旧摘要】\n{old}\n\n【新增对话片段】\n{frag}\n\n"
            "请把旧摘要与新增片段合并成一份更新后的中文摘要（≤300 字），"
            "保留：用户核心目标、关键事实（路径/数字/接口/表名）、已确认结论、未完成事项。"
            "只输出摘要正文。"
        )
    else:
        prompt = (
            f"【对话片段】\n{frag}\n\n"
            "请压缩成中文摘要（≤300 字），保留：用户核心目标、关键事实"
            "（路径/数字/接口/表名）、已确认结论、未完成事项。只输出摘要正文。"
        )
    try:
        r = await agent.router.chat(
            [{"role": "system", "content": SUMMARY_PROMPT},
             {"role": "user", "content": prompt}],
            model=agent._active_model(),
        )
        summary = (r.content or "").strip()[:600]
        if summary:
            state.scratchpad["history_summary"] = summary
    except Exception:  # noqa: BLE001 - 压缩失败保留旧摘要
        summary = old
    # 超级进化记忆 · FR-3.2：裁剪兜底——只在 ContextCompressor 真的裁掉内容时，
    # 用被裁片段检索**历史原文**（跨会话 transcripts 存档）把最相关的 1-2 条拼入摘要，
    # 替代纯摘要、防关键信息在压缩中丢失。**严格控制条数（≤2）与长度，避免 token 爆量**
    # （绝不全量注入检索结果——检索结果默认不进上下文，仅此兜底裁剪点启用）。
    summary = _append_transcript_fallback(agent, dropped, summary)
    return summary or old


def _append_transcript_fallback(agent, dropped: List[Dict[str, Any]], summary: str) -> str:
    """裁剪兜底：检索历史 transcripts，把最相关 1-2 条 user/assistant 原文拼入摘要。

    仅当真的裁掉 ≥2 条消息时启用；只取可信角色（user/assistant）原文；每条 ≤200 字。
    失败（无存档 / 检索异常）静默跳过，不影响压缩主流程。
    """
    try:
        store = getattr(agent, "_transcripts", None)
        if store is None or len(dropped) < 2:
            return summary
        # 用被裁片段构造检索词（取前几条文本，截短以聚焦核心意图）
        q = " ".join(str(m.get("content") or "")[:120] for m in dropped[:8]).strip()
        if not q:
            return summary
        hits = store.search_transcripts(q, k=2, roles=("user", "assistant"))
        if not hits:
            return summary
        extra = "\n".join(f"· {h['content'][:200]}" for h in hits)
        base = (summary or "").strip()
        return f"{base}\n【相关历史原文兜底】\n{extra}" if base else f"【相关历史原文兜底】\n{extra}"
    except Exception:  # noqa: BLE001
        return summary


_FROZEN_PREFIX = "以下为早期对话摘要（已压缩以节省上下文）"


def _is_frozen_summary(m: Dict[str, Any]) -> bool:
    """识别冻结摘要 system 消息（P1-1 尾部折叠：已生成摘要永不重写/重摘要）。

    冻结摘要带（锚后、活跃窗口前）是缓存前缀的一部分——若每次压缩把它吞进
    frag 重新摘要（LLM 非确定 → 文本每次不同），等于在锚后第 25 条位置制造
    「每轮都在变的断点」，其后全部内容（实测占 prompt 90%+）缓存全损。
    识别走内容前缀（不引入额外字段，避免泄漏给 LLM / 污染 repair_tool_pairs）。
    """
    return (m.get("role") == "system"
            and str(m.get("content") or "").startswith(_FROZEN_PREFIX))


async def maybe_compress_budget(agent, state: SynapseState,
                                 msgs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """token 预算监控 + 渐进压缩（LLM 调用前，第二道上下文防线）。

    估算本轮消息总 token，超预算 → 把旧历史（保留最近 KEEP_RECENT 条消息，
    含最新用户输入）压缩成摘要 system 消息插入头部。只影响本轮 msgs
    （持久裁剪仍由滑窗 trim_history 负责），摘要为尽力而为——失败原样返回，
    不阻塞主流程。压缩本身走 router.chat（不经过 llm_node，无递归风险）。

    2026-09-06（P1-1 尾部折叠）：缓存断点最小化。历史压缩曾把上次摘要也吞进
    frag 整体重摘要——LLM 摘要非确定，文本每轮变化 → 锚后断点每轮移动 →
    跨轮首调（step2）缓存恒全损（tmtopk9bh 实测 9 轮 step2 全损、同轮后续
    70-85%）。现在摘要生成即**冻结**（_is_frozen_summary）：永不重写、永不重摘要，
    只在新滑出消息攒够时**追加**一段新冻结摘要；若可压区只有冻结摘要而无新
    内容 → 宁带超预算体积继续（模型上限远高于预算线），也不制造新断点。
    """
    budget = agent.max_context_tokens
    total = estimate_tokens(json.dumps(msgs, ensure_ascii=False))
    if total <= budget:
        return msgs
    logger.info(
        f"[compress] 触发压缩: 当前~{total} token > 预算{budget}, "
        f"消息数={len(msgs)}, compress_count={state.scratchpad.get('_compress_count', 0) if state else 0}"
    )
    # 缺口1（2026-09-04）：同一任务内已连续压缩 ≥2 次仍超限 = 长任务信号——
    # 与其反复原地压缩（治不了 context anxiety），不如按 Anthropic harness 方案
    # 做一次 context reset：生成结构化交接产物（目标/已完成/关键事实/产物/下一步），
    # 干净重置后从交接清单续跑。当前用户消息必须保留。
    if state is not None and state.scratchpad.get("_compress_count", 0) >= 2:
        return await _context_reset(agent, state, msgs)
    keep_recent = 10
    if len(msgs) < keep_recent + 4:
        return msgs  # 消息太少，压缩无意义
    # 冻结前 3 条（system + 技能目录 + 工具目录）作为稳定前缀。
    # 历史最老 ANCHOR_TURNS*2 条同样冻结（与 trim_history.anchor_turns 对齐）：
    # 摘要绝不插在它们之前，保证 system→catalog→锚头 形成连续稳定前缀，命中缓存。
    ANCHOR_TURNS = 12
    ANCHOR_MSGS = ANCHOR_TURNS * 2
    head_n = min(3, len(msgs))
    head = msgs[:head_n]
    body = msgs[head_n:]
    # 可压缩区 = 锚之后的历史；判据 = 「存在可压中间段」，而非魔法条数。
    # 巨型 tool 载荷下条数少≠体积小（2026-09-06 实测 34 条 / 76k 字符），
    # 原 38 条硬闸门会把锚+keep 外只剩 1~4 条可压（体积极大）的场景一并挡死，
    # 与 trim_history 的条数闸门组成"压缩后自锁死"（摘要裁条数 → 永不够闸门
    # → 体积自由膨胀 → 命中率被冷启动全损压死）。
    anchor_body = body[:ANCHOR_MSGS]
    rest = body[ANCHOR_MSGS:]
    if len(rest) <= keep_recent:
        return msgs  # rest 全在最近窗口内，无中间段可摘（放弃，避免破坏稳定前缀）
    keep = rest[-keep_recent:]
    droppable = rest[:-keep_recent]
    # P1-1 尾部折叠：先隔离冻结摘要带（锚后已有摘要永不参与压缩/重写）。
    # 它们留在锚后原位，作为稳定前缀；新摘要只追加在带尾（断点唯一且收敛）。
    frozen = [m for m in droppable if _is_frozen_summary(m)]
    droppable = [m for m in droppable if not _is_frozen_summary(m)]
    # 不可压缩锚点：执行计划（Plan-and-Execute）必须保留，避免压缩丢规划（架构评审 P1）。
    # 前缀为「执行计划（参考」的 system 消息从 droppable 移出、前置到 keep。
    anchored = [m for m in droppable
                if m.get("role") == "system"
                and str(m.get("content", "")).startswith("执行计划（参考")]
    if anchored:
        droppable = [m for m in droppable if m not in anchored]
        keep = anchored + keep
    # 无新滑出可压内容（可压区只剩冻结摘要）→ 不重写冻结摘要制造缓存断点。
    # 宁带超预算体积继续：预算线远低于模型上限（实测 91k token 正常），
    # 压缩本身每次 ~9.3s LLM + 断全部后续前缀，比超预算更贵。
    if not droppable:
        return msgs
    # function calling 配对协议：清理孤立 assistant(tool_calls)/tool 消息
    cleaned: List[Dict[str, Any]] = []
    i = 0
    while i < len(droppable):
        m = droppable[i]
        if m.get("role") == "assistant" and m.get("tool_calls"):
            nxt = droppable[i + 1] if i + 1 < len(droppable) else None
            if nxt and nxt.get("role") == "tool" and nxt.get("tool_call_id") == m["tool_calls"][0]["id"]:
                cleaned.append(m)
                cleaned.append(nxt)
                i += 2
            else:
                i += 1  # 孤立 assistant(tool_calls) → 丢弃
        elif m.get("role") == "tool":
            i += 1      # 孤立 tool → 丢弃
        else:
            cleaned.append(m)
            i += 1
    frag = "\n".join(
        f"[{m.get('role')}] {str(m.get('content') or '')[:200]}"
        for m in cleaned[-40:]
    )[:4000]
    if not frag.strip():
        return msgs
    try:
        r = await agent.router.chat(
            [{"role": "system", "content": SUMMARY_PROMPT},
             {"role": "user", "content":
              f"【对话片段】\n{frag}\n\n请压缩成中文摘要（≤300 字），保留：用户核心目标、"
              "关键事实（路径/数字/接口/表名）、已确认结论、未完成事项。只输出摘要正文。"}],
            model=agent._active_model(),
        )
        summary = (r.content or "").strip()[:600]
    except Exception:  # noqa: BLE001 - 压缩失败不阻塞
        return msgs
    if not summary:
        return msgs
    summary_msg = {"role": "system",
                   "content": f"{_FROZEN_PREFIX}：\n{summary}"}
    # 摘要插在冻结带尾（锚 + 已有冻结摘要之后）、保留区之前——冻结带内文本
    # 永不重写，缓存断点只发生在新追加摘要处（每次压缩后收敛，跨轮 step2 命中）。
    new_body = anchor_body + frozen + [summary_msg] + keep
    repaired = repair_tool_pairs(new_body)
    # 写回 state.messages（仅历史体，不含 3 条 system）以停止每轮重复压缩造成的缓存前缀抖动。
    if state is not None:
        state.messages = repaired
        state.scratchpad.pop("history_summary", None)  # 摘要已入历史，避免与 llm_node 注入重复
        _after = estimate_tokens(json.dumps(repair_tool_pairs(head + new_body), ensure_ascii=False))
        state.scratchpad["_last_compress"] = {
            "dropped": len(cleaned), "summary_len": len(summary),
            "before_tokens": total, "after_tokens": _after,
        }
        # 压缩历史：记录每次压缩的时间、前后token、压缩条数
        _hist = state.scratchpad.setdefault("_compress_history", [])
        _hist.append({
            "ts": time.time(),
            "before_tokens": total,
            "after_tokens": _after,
            "dropped_msgs": len(cleaned),
            "summary_len": len(summary),
            "compress_count": state.scratchpad.get("_compress_count", 0) + 1,
        })
        if len(_hist) > 20:
            _hist[:] = _hist[-20:]
        state.scratchpad["_compress_count"] = \
            state.scratchpad.get("_compress_count", 0) + 1
        logger.info(
            f"[compress] 压缩完成: {total}→{_after} token, "
            f"压缩{len(cleaned)}条消息, 摘要{len(summary)}字"
        )
    return repair_tool_pairs(head + new_body)



HANDOFF_PROMPT = (
    "你是长任务交接员。对话上下文即将重置，请把下面的对话片段蒸馏成一份"
    "给下一个实例看的结构化交接产物（Markdown，≤350 字），分节："
    "## 目标 / ## 已完成 / ## 关键事实（路径/数字/名称）/ ## 产物（文件/URL）/ "
    "## 下一步。只输出正文，不要评论。"
)


async def _context_reset(agent, state: SynapseState,
                         msgs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """context reset + 结构化交接（2026-09-04，缺口1）。

    与压缩的区别：压缩=原地摘要续接（同一份越来越长的历史）；重置=干净的新
    开局，只带一份交接产物。触发条件：同任务连续压缩 ≥2 次仍超预算。
    保留：3 条头部 system（稳定前缀/缓存）+ 当前最新用户消息 + 交接产物。
    失败语义：LLM 失败则退回普通压缩路径（不阻塞）。
    """
    keep_recent = 10
    if len(msgs) < keep_recent + 4:
        return msgs  # 太短，重置无意义
    head_n = min(3, len(msgs))
    head = msgs[:head_n]
    body = msgs[head_n:]
    frag = "\n".join(
        f"[{m.get('role')}] {str(m.get('content') or '')[:200]}"
        for m in body[-60:]
    )[:4000]
    plan = ""
    try:
        plan = str(state.scratchpad.get("plan") or "")[:800]
    except Exception:  # noqa: BLE001
        plan = ""
    prompt = (f"【执行计划】\n{plan or '（无）'}\n\n【对话片段】\n{frag}")
    try:
        r = await agent.router.chat(
            [{"role": "system", "content": HANDOFF_PROMPT},
             {"role": "user", "content": prompt}],
            model=agent._active_model(),
        )
        handoff = (r.content or "").strip()[:800]
    except Exception:  # noqa: BLE001 - 交接失败退回压缩路径
        state.scratchpad["_compress_count"] = 0  # 防死循环：重置计数清零走压缩
        return await maybe_compress_budget(agent, state, msgs)
    if not handoff:
        state.scratchpad["_compress_count"] = 0
        return await maybe_compress_budget(agent, state, msgs)
    last_user = next((m for m in reversed(body) if m.get("role") == "user"), None)
    handoff_msg = {"role": "system",
                   "content": ("上一阶段已结束并重置上下文。以下是结构化交接产物，"
                               "请从此续跑（当前任务的新输入见后续用户消息）：\n" + handoff)}
    new_msgs = head + [handoff_msg] + ([last_user] if last_user else [])
    state.messages = repair_tool_pairs(list(new_msgs))
    state.scratchpad["_compress_count"] = 0
    state.scratchpad["_ctx_reset"] = {
        "handoff_len": len(handoff),
        "dropped_msgs": len(body) - (1 if last_user else 0),
    }
    logger.info(f"[ctx-reset:{state.thread_id[-8:]}] 上下文重置：交接产物 {len(handoff)} 字，"
          f"丢弃 {len(body) - (1 if last_user else 0)} 条历史（当前输入保留）", flush=True)
    return repair_tool_pairs(head + [handoff_msg] + ([last_user] if last_user else []))


async def restore_session(agent, thread_id: str) -> SynapseState:
    """从 SQLite saver 恢复会话（跨重启）；无记录则新建。"""
    try:
        snap = await agent.saver.load(thread_id)
        if snap is not None:
            snap.max_steps = agent.max_steps
            # 剥离程序运行瞬态键（2026-09-05：#7 restore 复活旧线程状态——401 之谜
            # 的触发器）。任何线程 ID 撞上历史持久化状态都会带着旧 scratchpad 复活：
            # 残留的 _program_id 会让普通 loop 的 node_end 被 ledger 误归因到该程序、
            # _program_budget/_program_tokens 会让后续误触发预算护栏。
            # 这些键由 _exec_program 每次运行前重新注入（运行期瞬态，不属会话记忆），
            # 恢复旧值纯属污染。审批挂起键（_pending_approval_node / tool_call /
            # _interrupt）**不**在此列——resume 续跑仍需要它们。
            sp = snap.scratchpad
            for _pk in [k for k in sp if k.startswith("_program")]:
                sp.pop(_pk, None)
            agent.sessions[thread_id] = snap
            prune_sessions(agent, thread_id)
            return snap
    except Exception:  # noqa: BLE001 - 恢复失败回退新会话
        logger.warning("会话恢复失败，回退到新会话: thread_id=%s", thread_id, exc_info=True)
    state = SynapseState(thread_id=thread_id, messages=[], max_steps=agent.max_steps)
    agent.sessions[thread_id] = state
    prune_sessions(agent, thread_id)
    return state


def prune_sessions(agent, keep: str) -> None:
    """内存会话 LRU 上限：超出 _MAX_SESSIONS 时按插入序淘汰最旧会话（保留当前 keep）。

    SQLite 已落盘全部会话，此处仅清理内存副本——被淘汰会话下次访问会经
    restore_session 从磁盘恢复，功能无损。

    线程安全：只删除确定不需要的旧会话，不创建临时列表推导。
    """
    if len(agent.sessions) <= _MAX_SESSIONS:
        return
    overflow = len(agent.sessions) - _MAX_SESSIONS
    # 直接遍历并删除，避免创建临时列表（O(n) 但更高效）
    removed = 0
    for tid in list(agent.sessions.keys()):
        if removed >= overflow:
            break
        if tid != keep:
            agent.sessions.pop(tid, None)
            # 同步清理步级快照（图内核每节点都深拷贝整个 state 存这里）——
            # 只清 sessions 不清 saver，被淘汰 thread 的整份 state 深拷贝会永久滞留（内存泄漏）
            saver = getattr(agent, "_step_saver", None)
            if saver is not None:
                try:
                    saver._store.pop(tid, None)
                except Exception:  # noqa: BLE001
                    pass
            # 同步清理其余 per-thread 字典（2026-09-02 审计修复：这些此前只增不减，
            # 长跑多会话内存稳步上涨）——被淘汰 thread 的锁/硬锁/故障计数一并释放
            for attr in ("_thread_locks", "_tool_stop_locks", "_group_failures",
                         "_cmd_fail_windows"):
                d = getattr(agent, attr, None)
                if isinstance(d, dict):
                    d.pop(tid, None)
            # tracer 的 per-thread 统计（_tokens 有自剪枝，_started 无）——对齐清理
            tracer = getattr(agent, "tracer", None)
            if tracer is not None:
                for attr in ("_tokens", "_started"):
                    d = getattr(tracer, attr, None)
                    if isinstance(d, dict):
                        for k in [k for k in d if (k if not isinstance(k, tuple) else k[0]) == tid]:
                            d.pop(k, None)
            removed += 1


def persist_session(agent, thread_id: str, state: SynapseState) -> None:
    """异步落盘会话（不阻塞响应；失败静默——内存副本仍在）。"""
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(agent.saver.save(thread_id, state))
        agent._bg_tasks.add(task)
        task.add_done_callback(agent._bg_tasks.discard)
    except Exception:  # noqa: BLE001
        pass
