"""message_manager.py — 长会话消息列表硬上限 + 自动摘要（防 OOM）。"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

logger = logging.getLogger("synapse_agent.message_manager")

SUMMARY_PREFIX = "[会话摘要] "

_SUMMARIZE_BATCH = 50

def _cfg_max_messages() -> int:
    return int(os.environ.get("SA_MAX_MESSAGES", "0"))

def _cfg_summary_threshold() -> int:
    return int(os.environ.get("SA_SUMMARY_THRESHOLD", "0"))

def _cfg_auto_summary() -> bool:
    return os.environ.get("SA_AUTO_SUMMARY", "1") != "0"

def is_protected_system(m: Dict[str, Any]) -> bool:
    """系统提示（非摘要消息）始终保留，不参与压缩/裁剪。"""
    return m.get("role") == "system" and not str(m.get("content") or "").startswith(SUMMARY_PREFIX)

async def _llm_summarize(agent: Any, msgs: List[Dict[str, Any]]) -> str:
    """调用当前活跃模型把一批对话消息压缩成简短中文摘要（≤600 字）。"""
    from app.tools_builtin import SUMMARY_PROMPT
    from app.models.models_config import configured_default_model

    frag = "\n".join(
        f"[{m.get('role')}] {str(m.get('content') or '')[:300]}" for m in msgs
    )[:6000]
    prompt = (
        f"【对话片段】\n{frag}\n\n"
        "请压缩成一份中文摘要（≤300 字），保留：用户核心目标、关键事实"
        "（路径/数字/接口/表名）、已确认结论、未完成事项。只输出摘要正文。"
    )
    try:
        model = agent._active_model() or configured_default_model()
    except Exception:  # noqa: BLE001 - 模型解析失败时用默认模型
        model = None
    r = await agent.router.chat(
        [{"role": "system", "content": SUMMARY_PROMPT},
         {"role": "user", "content": prompt}],
        model=model,
    )
    return (r.content or "").strip()[:600]

def _fallback_summary(msgs: List[Dict[str, Any]]) -> str:
    """LLM 摘要失败时的降级：把最早几条消息拼成纯文本摘要，绝不崩溃。"""
    return "；".join(
        f"[{m.get('role')}] {str(m.get('content') or '')[:120]}" for m in msgs[:5]
    )

def _hard_trim(msgs: List[Dict[str, Any]], max_n: int) -> List[Dict[str, Any]]:
    """硬裁剪：保留全部受保护系统消息 + 最近的非系统消息。"""
    protected_idx = [i for i, m in enumerate(msgs) if is_protected_system(m)]
    nonprot_idx = [i for i, m in enumerate(msgs) if not is_protected_system(m)]
    budget_nonprot = max(0, max_n - len(protected_idx))
    keep_nonprot = set(nonprot_idx[-budget_nonprot:]) if budget_nonprot > 0 else set()
    keep = set(protected_idx) | keep_nonprot
    return [m for i, m in enumerate(msgs) if i in keep]

async def _summarize_oldest_async(
    agent: Any, msgs: List[Dict[str, Any]]
) -> Optional[List[Dict[str, Any]]]:
    """``_summarize_oldest`` 的 async 版本：真正 await LLM 摘要，失败降级拼接。"""
    nonprot_idx = [i for i, m in enumerate(msgs) if not is_protected_system(m)]
    batch_idx = nonprot_idx[:_SUMMARIZE_BATCH]
    if not batch_idx:
        return None
    batch_set = set(batch_idx)
    batch_msgs = [msgs[i] for i in batch_idx]
    first = batch_idx[0]

    try:
        text = await _llm_summarize(agent, batch_msgs)
    except Exception as exc:  # noqa: BLE001 - 摘要失败降级拼接，绝不影响主流程
        logger.warning("LLM 摘要失败，降级为拼接裁剪: %s", exc)
        text = ""
    if not text:
        text = _fallback_summary(batch_msgs)

    summary_msg = {"role": "system", "content": SUMMARY_PREFIX + text}
    out: List[Dict[str, Any]] = []
    for i, m in enumerate(msgs):
        if i in batch_set:
            if i == first:
                out.append(summary_msg)
        else:
            out.append(m)
    return out

async def enforce_message_cap(agent: Any, state: Any) -> Dict[str, Any]:
    """消息列表硬上限 + 自动摘要主入口（每次用户/assistant 消息后调用）。"""
    msgs = state.messages
    n = len(msgs)
    max_n = _cfg_max_messages()
    thresh = _cfg_summary_threshold()
    stats: Dict[str, Any] = {"before": n, "after": n, "action": "none"}

    if max_n <= 0 and thresh <= 0:
        return stats
    if thresh > 0 and n <= thresh and (max_n <= 0 or n <= max_n):
        return stats

    if getattr(agent, "_msg_cap_busy", False):
        return stats

    if max_n > 0 and n > max_n:
        kept = _hard_trim(msgs, max_n)
        state.messages = kept
        logger.info("消息已裁剪，保留最近 %d 条", len(kept))
        stats.update(after=len(kept), action="hard_trim", removed=n - len(kept))
        return stats

    if thresh > 0 and n > thresh and _cfg_auto_summary():
        agent._msg_cap_busy = True
        try:
            replaced = await _summarize_oldest_async(agent, msgs)
            if replaced is not None:
                state.messages = replaced
                logger.info("消息摘要完成：%d → %d", n, len(replaced))
                stats.update(after=len(replaced), action="summary",
                              removed=n - len(replaced))
        finally:
            agent._msg_cap_busy = False
    return stats
