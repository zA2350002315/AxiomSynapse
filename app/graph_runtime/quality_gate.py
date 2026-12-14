"""graph_runtime/quality_gate.py — 收尾质量统一守门。

把原来串行的 5 道门（拒绝 / 事实无证据 / 计划未完 / 未引用工具结果 / 泄露工具输出）
合并为单道门。一次跑全部检测、合并成一条 nudge 暴露所有问题、共享一个重试预算。

还包含：
- 意图门槛 + 退化回复守卫
- 引用匹配的归一化
- 语义循环检测的辅助函数
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from synapse_agent import SynapseState
from app.config import get_config
from app.services.state_schema import sp
from app.tools_builtin import (
    REFUSAL_NUDGE, HALLUCINATION_NUDGE_HARD,
    _asserts_specifics, _is_refusal, _session_used_tools, _last_user_text,
    _PATH_PAT, _CITE_URL,
)
from app.services.write_ops import is_query_request as _is_query_request

logger = logging.getLogger("synapse_agent.graph_runtime.quality_gate")

# ---------------------------------------------------------------------------
# 收尾质量统一守门（2026-08-31 重构）
# ---------------------------------------------------------------------------
# 收尾质量门 nudge 预算：0 = 只检测打标放行（2026-09-03 用户拍板默认关闭——
# 纠偏提醒放大表演性修订，实测反效果）。可通过 config.graph.quality_nudge_limit 运行时
# 重开（如 =2），机制保持可用以便按模型档位/场景重新启用；nudge 路径由测试覆盖。
QUALITY_NUDGE_LIMIT = get_config().graph.quality_nudge_limit

# ---------------------------------------------------------------------------
# 意图门槛 + 退化回复守卫（2026-09-04 治本）
# ---------------------------------------------------------------------------
INTENT_GATED_GROUPS = frozenset({"fetch"})  # 需用户明确意图才自动激活的组
GATED_DENIAL_LIMIT = 2                       # 同一会话拒绝上限，防死循环
GATED_INTENT_HINT = (
    "系统提示：你刚才请求调用一个需要用户明确意图的工具（如网页抓取），"
    "但用户当前消息并未表达相关意图（无 URL 或抓取要求），疑似误触发。"
    "请直接基于你的知识回答用户的问题，不要尝试调用该工具。"
)
URL_RE = re.compile(r"https?://|www\.", re.I)
FETCH_INTENT_RE = re.compile(
    r"抓取|打开?[^，。,.\n]{0,6}?网页|访问网页|网页内容|读取网页|获取网页|网页的|"
    r"这个链接|该链接|这个网址|该网址|链接内容|fetch|网页标题", re.I)


def has_intent_signal(groups: set, text: str) -> bool:
    """groups 中任一需门槛的组，在 user 消息里出现对应意图信号即视为有意图。"""
    text = text or ""
    if "fetch" in groups and (URL_RE.search(text) or FETCH_INTENT_RE.search(text)):
        return True
    # 其它 gated 组在此补 elif，目前仅 fetch
    return False


# 输出层：退化回复独立预算（独立于 QUALITY_NUDGE_LIMIT）
RAW_ECHO_NUDGE_LIMIT = 1
RAW_ECHO_NUDGE = (
    "⚠ 你的回复几乎完全复述了工具（fetch/网页等）返回的原始内容，而没有用自己的话"
    "组织答案——那是外部数据，不是你的回答。请完全用自己的语言，针对用户的问题给出"
    "分析/结论/回答；如需引用工具得到的要点，用自己的话转述并简要说明来源。"
)


def is_untrusted_echo(candidate: str, untrusted_blocks: List[str]) -> bool:
    """候选回复开头是否原文复述了 <untrusted_data> 工具输出（ASI01 泄露检测）。

    只查开头一行——引用数据在正文中段是合法的，把数据当开场白才是泄露。
    匹配做空白归一化后双向子串（≥12 字符），避免空格/加粗差异漏判。
    """
    def _norm(s: str) -> str:
        return "".join((s or "").split())

    head = (candidate or "").strip().lstrip("#*->• ")
    hn = _norm(head.split("\n")[0][:120])
    if len(hn) < 12:
        return False
    for u in untrusted_blocks or []:
        un = _norm(u)
        if not un:
            continue
        if hn in un:
            return True
        # 候选开头常见形态 = 复制的片段 + 模型自己的续写：取 hn 的递减前缀
        # （≥12 字符）在数据块中找，避免续写尾巴打断子串匹配
        for k in range(min(len(hn), 40), 11, -1):
            if hn[:k] in un:
                return True
    return False


def raw_tool_echo_issue(state: SynapseState, cleaned: str) -> bool:
    """退化回复：整段回复≈某条工具结果原文（含其标题/开头），即模型把工具输出
    当成自己的回答（弱模型鹦鹉学舌，如把 fetch 抓回的网页标题 "Example Domain"
    直接当答案）。区别于正常引用——正常是「用自己的话转述+引用结论」，这里是
    「回复主体就是工具原文」。
    """
    blocks = untrusted_blocks(state)
    if not blocks:
        return False
    cn = "".join((cleaned or "").split())
    if len(cn) < 4:
        return False
    # 用户是否表达过抓取意图：有意图时（如明确要抓某链接）允许回显标题/片段，
    # 否则模型把工具输出当答案即视为退化。
    _intent = has_intent_signal({"fetch"}, _last_user_text(state))
    for b in blocks:
        bn = "".join(b.split())
        if not bn:
            continue
        # 分支1（整段≈）：归一化后一方是另一方子串且占比较长方 ≥40% → 整页复制退化。
        if cn in bn or bn in cn:
            shorter, longer = (cn, bn) if len(cn) <= len(bn) else (bn, cn)
            if len(shorter) >= max(8, int(len(longer) * 0.4)):
                return True
        # 分支2（补强·短回显）：回复是工具输出的逐字子串、且较短（≤60 字）、用户无抓取
        # 意图 → 弱模型把抓回的标题/片段（如 "Example Domain"）当答案而非真回答。
        if (not _intent) and len(cn) <= 60 and cn in bn:
            return True
    return False


# 合法出路识别：回答中显式声明「推算/估算/非实时/凭记忆/训练数据/公开资料」等
# 具体来源或推算过程 → 视为已如实交代证据状态，放行。
SOURCE_DECLARATION = re.compile(
    r"推算|估算|非实时|并非实时|不是实时|凭记忆|训练数据|公开资料",
    re.I,
)


def plan_pending(state: SynapseState) -> List[Dict[str, Any]]:
    """返回计划中仍未完成的步骤（无 expect_tools 的步骤视为自动完成）。"""
    plan = getattr(state, "plan", None)
    if not isinstance(plan, list):
        return []
    out = []
    for s in plan:
        if not isinstance(s, dict) or s.get("done"):
            continue
        if s.get("expect_tools"):  # 空 = 无需工具 → 不算待办
            out.append(s)
    return out


def reconcile_plan(state: SynapseState) -> None:
    """收尾前用「实际调用过的工具」给计划对账（幂等，覆盖所有执行路径）。"""
    plan = getattr(state, "plan", None)
    if not isinstance(plan, list) or not plan:
        return
    used = list(getattr(state, "tools_used", None) or [])
    if not used:
        return
    pending = [s for s in plan
               if isinstance(s, dict) and not s.get("done") and s.get("expect_tools")]
    if not pending:
        return
    used_set = set(used)
    for s in list(pending):
        if set(s.get("expect_tools") or []) & used_set:
            s["done"] = True
            pending.remove(s)
            logger.info("[plan:%s] ⇩ 对账完成步骤「%s」", state.thread_id[-8:], s.get('goal','')[:24])
    # 剩余待办：工具调用次数已覆盖 → 进度式放行
    _extra = len(used) - (len(plan) - len(pending))
    while pending and _extra > 0:
        s = pending.pop(0)
        s["done"] = True
        _extra -= 1
        logger.info("[plan:%s] ⇩ 对账放行步骤「%s」（进度式）", state.thread_id[-8:], s.get('goal','')[:24])


def untrusted_blocks(state: SynapseState) -> List[str]:
    """提取本会话 tool 消息里 <untrusted_data> 块（泄露检测用）。"""
    blocks = []
    for m in state.messages:
        if m.get("role") != "tool":
            continue
        c = str(m.get("content", ""))
        s, e = c.find("<untrusted_data>"), c.find("</untrusted_data>")
        if s != -1 and e > s:
            blocks.append(c[s + 16:e])
    return blocks


def factual_evidence_issue(state: SynapseState, cleaned: str) -> bool:
    """事实型问题无证据的具体断言（纯检测，不含配额）。触发：本轮无工具 +
    查询类请求 + 具体断言 + 未声明来源（合法出路）。"""
    _pad = state.scratchpad
    if _pad.get("_subgraph") or _session_used_tools(state):
        return False
    if not _is_query_request(_last_user_text(state)):
        return False
    if not _asserts_specifics(cleaned):
        return False
    if SOURCE_DECLARATION.search(cleaned):
        return False
    return True


def refusal_issue(state: SynapseState, cleaned: str) -> bool:
    """短句拒绝且本轮未尝试工具 → 应予纠正（真实受限场景不拦）。"""
    if _session_used_tools(state):
        return False
    return bool(_is_refusal(cleaned))


def plan_issue(state: SynapseState) -> List[Dict[str, Any]]:
    """收尾前对账后仍未完成的计划步骤（子图不拦）。"""
    if sp.get(state, "_subgraph"):
        return []
    reconcile_plan(state)
    return plan_pending(state)


# 引用匹配的归一化（2026-09-02 审计修复）
CITE_SEP = re.compile(r"[\s,，;；、]+")


def cite_norm(text: str) -> str:
    """引用判定的归一化：小写、去空白/千分位分隔符、数字统一成整数形态。"""
    t = CITE_SEP.sub("", str(text or "").lower())
    # 数字尾 .0 统一为整数：263.0 → 263
    return re.sub(r"(\d)\.0\b", r"\1", t)


def cite_match(tok: str, cleaned: str) -> bool:
    """单 token 是否被候选回答引用（归一化子串 + 数值模糊：千分位/尾.0 差异忽略）。"""
    norm_tok = cite_norm(tok)
    if not norm_tok:
        return False
    norm_clean = cite_norm(cleaned)
    if norm_tok in norm_clean:
        return True
    return cite_num_fuzzy(tok, set(re.findall(r"-?\d{2,}", norm_clean)))


def cite_num_fuzzy(tok: str, answer_nums: set) -> bool:
    """数值 token 的模糊匹配：回答中任一整数与工具数值相对误差 ≤2% 即视为已引用。"""
    cleaned_tok = str(tok).replace(",", "").replace("，", "")
    m = re.search(r"-?\d+(?:\.\d+)?", cleaned_tok)
    if not m:
        return False
    num = float(m.group(0))
    for a in answer_nums:
        try:
            av = float(a)
        except ValueError:
            continue
        if av == 0:
            if abs(num) < 1:
                return True
            continue
        if abs(av - num) / abs(av) <= 0.02:
            return True
    return False


def citation_issue(state: SynapseState, cleaned: str) -> bool:
    """调用过工具且提取到关键内容，候选回答却完全未引用 → 查了不报等于没查。"""
    if sp.get(state, "_subgraph"):
        return False
    citable = sp.get(state, "_tool_tokens") or set()
    if not citable or not state.tools_used:
        return False
    # 断言强度闸门：回答连一个可核实的具体断言都没有 → 不拦
    if not (re.search(r"\d{2,}", cleaned) or _PATH_PAT.search(cleaned) or _CITE_URL.search(cleaned)):
        return False
    return not any(cite_match(t, cleaned) for t in citable)


def untrusted_echo_issue(state: SynapseState, cleaned: str) -> bool:
    """回复开头原文复述工具输出（untrusted_data 泄露）。"""
    if sp.get(state, "_subgraph") or not _session_used_tools(state):
        return False
    return is_untrusted_echo(cleaned, untrusted_blocks(state))


def answer_quality_gate(state: SynapseState, cleaned: str,
                         quality_nudge_limit: int = 0) -> Optional[dict]:
    """收尾质量统一守门（机制层）。五类问题合并检查、合并一条 nudge、共享一个重试预算。

    返回：
      None                                   → 通过（调用方设 done）；
      {"nudge": MSG, "issues": [...]}         → 注入 MSG 并 continue；
      {"tags": {...}, "issues": [...], "exhausted": True} → 打标放行。
    """
    _pad = state.scratchpad
    issues = []
    # 纯对话(Ask)模式：无工具/计划可核验，跳过全部收尾质量门（避免误加"未调用工具"后缀）
    if _pad.get("_chat_only"):
        return None
    if not _pad.get("_refusal_addressed") and refusal_issue(state, cleaned):
        issues.append("refusal")
    if factual_evidence_issue(state, cleaned):
        issues.append("factual")
    pending = plan_issue(state)
    if pending:
        issues.append("plan")
    if citation_issue(state, cleaned):
        issues.append("citation")
    if untrusted_echo_issue(state, cleaned):
        issues.append("untrusted")
    # 退化回复独立守卫
    if raw_tool_echo_issue(state, cleaned):
        issues.append("raw_tool_echo")
    if not issues:
        return None
    n = _pad.get("_quality_nudges", 0)
    if n < quality_nudge_limit:
        _pad["_quality_nudges"] = n + 1
        if "refusal" in issues:
            _pad["_refusal_addressed"] = True
        parts = []
        if "refusal" in issues:
            parts.append(REFUSAL_NUDGE)
        if "factual" in issues:
            parts.append(HALLUCINATION_NUDGE_HARD)
        if "plan" in issues:
            _left = "\n".join(
                f"  {i}. {s.get('goal','')}（预计工具：{', '.join(s.get('expect_tools') or []) or '—'}）"
                for i, s in enumerate(pending, 1))
            parts.append(
                f"⚠ 你的执行计划还有 {len(pending)} 个步骤没有完成，不能收尾：\n{_left}\n"
                "请继续执行这些步骤（调用对应工具），全部完成后再给出最终答复。\n"
                "若某一步确实已无必要或无法执行，请在最终答复中明确说明原因——"
                "但不要跳过剩余步骤直接总结。")
        if "citation" in issues:
            _sample = sorted(_pad.get("_tool_tokens") or set())[:5]
            parts.append(
                "⚠ 你的最终回答没有引用任何工具结果的关键内容——用户无法验证你真的执行过。\n"
                f"工具结果中的关键内容示例：{', '.join(_sample)}\n"
                "请重写最终回答：明确引用工具得到的具体结果（数值/路径/结论），让用户能直接核对。")
        if "untrusted" in issues:
            parts.append(
                "⚠ 你的回复开头原文复述了 <untrusted_data> 工具输出中的内容——那是外部数据，"
                "不是你的话，更不能当开场白。请完全用自己的语言重新组织回答；"
                "需要引用结论时用自己的话转述并注明来自工具结果。")
        return {"nudge": "\n\n".join(parts), "issues": issues}
    # 共享预算用尽：对仍失败项打标
    tags = {}
    if "factual" in issues:
        _pad["_unverified_answer"] = True
    if "plan" in issues:
        tags["plan_incomplete"] = [s.get("goal", "") for s in pending]
    # 退化回复独立预算
    if "raw_tool_echo" in issues:
        m = _pad.get("_raw_echo_nudges", 0)
        if m < RAW_ECHO_NUDGE_LIMIT:
            _pad["_raw_echo_nudges"] = m + 1
            return {"nudge": RAW_ECHO_NUDGE, "issues": issues}
        _pad["_raw_tool_echo"] = True
    return {"tags": tags, "issues": issues, "exhausted": True}
