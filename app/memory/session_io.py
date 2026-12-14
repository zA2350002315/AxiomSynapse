"""session_io.py — 会话与历史 IO（从 agent_engine.py 解耦）。"""
from __future__ import annotations

import asyncio
import json
import time
import logging
from typing import Any, Dict, List, Optional

from synapse_agent import SynapseState
from synapse_agent.llm import _REASONING_FALLBACK  # 推理模型工具轮 reasoning 回传占位（与 llm.normalize_input 同源）
from app.tools_builtin import estimate_tokens, SUMMARY_PROMPT
from app.services.state_schema import sp

logger = logging.getLogger("synapse_agent.session_io")

def repair_tool_pairs(msgs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """返回新的消息列表，强制 function-calling 配对不变量（发给 LLM 前的最后护栏）。"""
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
                m2 = dict(m)
                m2.pop("tool_calls", None)
                m2.setdefault("reasoning_content", _REASONING_FALLBACK)
                if not m2.get("content"):
                    m2["content"] = ""
                out.append(m2)
            i = j
        elif m.get("role") == "tool":
            i += 1
        else:
            out.append(m)
            i += 1
    return out

_MAX_SESSIONS = 200

def sanitize_messages(state: SynapseState) -> None:
    """清理消息历史中孤立的 assistant(tool_calls) / tool 消息。"""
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
                _aid = tcs[matched].get("id")
                if _aid and msgs[j].get("tool_call_id") == _aid:
                    matched += 1
                j += 1
            if matched == n:
                keep.update(range(i, j))
                i = j
            else:
                i += 1  # 孤立/部分配对的 assistant(tool_calls) → 丢弃
        else:
            i += 1
    msgs[:] = [m for idx, m in enumerate(msgs)
               if idx in keep
               or (m.get("role") != "tool"
                   and not (m.get("role") == "assistant" and m.get("tool_calls")))]

def seal_orphan_user(state: SynapseState) -> None:
    """新轮次入队前收尾"孤儿 user"（2026-09-06 机制层防线）。"""
    msgs = state.messages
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
_OFFLOAD_MARKS = ("已离线保存", "已落盘至")  # 超长输出已落盘的引用标记，含此标记的消息不再精简

def _structured_workspace_snapshot(state: SynapseState) -> str:
    """确定性提取活跃工作区与本会话已读写文件路径，确保上下文压缩不丢失工作面。"""
    lines: List[str] = []
    try:
        from app.infra import sandbox
        lines.append(f"- 当前工作区：{sandbox._workdir()}")
    except Exception:  # noqa: BLE001
        pass
    touched: List[str] = []
    seen: set[str] = set()
    for entry in getattr(state, "tool_calls_log", None) or []:
        if not isinstance(entry, dict):
            continue
        args = entry.get("args") or {}
        for k in ("path", "source", "destination"):
            v = str(args.get(k) or "").strip()
            if v and v != "." and v not in seen:
                seen.add(v)
                touched.append(v)
                if len(touched) >= 25:
                    break
        if len(touched) >= 25:
            break
    if touched:
        lines.append(f"- 已涉及文件/路径：{', '.join(touched)}")
    if not lines:
        return ""
    return "【工作区与文件上下文】\n" + "\n".join(lines)

def _slim_stale_tools(anchor: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """锚区陈旧工具输出一次性精简（2026-09-04，缺口2）。"""
    changed = False
    for m in anchor:
        if m.get("role") != "tool":
            continue
        c = str(m.get("content") or "")
        if len(c) <= _SLIM_LIMIT or c.startswith(_SLIM_MARK) or any(mk in c for mk in _OFFLOAD_MARKS):
            continue
        m["content"] = (f"{_SLIM_MARK}，关键信息已入摘要] "
                        f"{c[:_SLIM_KEEP]}…（原 {len(c)} 字符）")
        changed = True
    return anchor if changed else anchor

def trim_history(state: SynapseState, anchor_turns: int = 12,
                 recent_turns: int = 8, *, token_budget: Optional[int] = None) -> List[Dict[str, Any]]:
    """稳定锚裁剪：冻结最老 ``anchor_turns`` 轮作为缓存锚（头部分叉仅限陈旧"""
    msgs = state.messages
    if token_budget is not None and estimate_tokens(json.dumps(msgs, ensure_ascii=False)) <= token_budget:
        return []
    anchor_n = anchor_turns * 2
    recent_n = recent_turns * 2
    if len(msgs) <= anchor_n + recent_n:
        return []
    middle = list(msgs[anchor_n: len(msgs) - recent_n])
    anchor = list(msgs[:anchor_n])
    recent = list(msgs[-recent_n:])
    while anchor and anchor[-1].get("role") == "assistant" and anchor[-1].get("tool_calls"):
        anchor.pop()
    while recent and recent[0].get("role") == "tool":
        recent.pop(0)
    while (recent and recent[0].get("role") == "assistant"
           and recent[0].get("tool_calls")):
        _tcid = recent[0]["tool_calls"][0].get("id")
        if _tcid and any(m.get("role") == "tool" and m.get("tool_call_id") == _tcid
                         for m in recent[1:]):
            break  # tool 在本窗口内，配对有效，保留
        recent.pop(0)
    while (recent and recent[-1].get("role") == "assistant"
           and recent[-1].get("tool_calls")):
        _tcid = recent[-1]["tool_calls"][0].get("id")
        if _tcid and any(m.get("role") == "tool" and m.get("tool_call_id") == _tcid
                         for m in recent[:-1]):
            break  # tool 在本窗口内，配对有效，保留
        recent.pop()
    state.messages = anchor + recent
    return middle

async def compress_history(agent, state: SynapseState, dropped: List[Dict[str, Any]]) -> str:
    """将完整历史片段与旧摘要合并为交接记录，保留事实、约束和未完成工作。"""
    old = (state.history_summary if state.history_summary is not None else "")
    frag = "\n".join(
        f"[{m.get('role')}] {str(m.get('content') or '')}"
        for m in dropped
    )
    if not frag.strip():
        return old
    if old:
        prompt = (
            f"【旧摘要】\n{old}\n\n【新增对话片段】\n{frag}\n\n"
            "请合并为完整的中文交接记录，不设字数上限。"
            "保留用户目标、约束、关键事实（路径/数字/接口/表名）、已确认结论、未完成事项及恢复所需细节。"
            "只输出摘要正文。"
        )
    else:
        prompt = (
            f"【对话片段】\n{frag}\n\n"
            "请整理为中文交接记录，不设字数上限；保留用户目标、约束、关键事实"
            "（路径/数字/接口/表名）、已确认结论、未完成事项及恢复所需细节。只输出交接正文。"
        )
    try:
        async with asyncio.timeout(60):  # 压缩是辅助操作，60s 超时防无限挂起
            r = await agent.router.chat(
                [{"role": "system", "content": SUMMARY_PROMPT},
                 {"role": "user", "content": prompt}],
                model=agent._active_model(),
            )
        summary = (r.content or "").strip()
        if summary:
            snap = _structured_workspace_snapshot(state)
            if snap and "【工作区与文件上下文】" not in summary:
                summary = f"{snap}\n\n{summary}"
            state.history_summary = summary
            sp.set(state, "_compress_count",
                sp.get(state, "_compress_count", 0) + 1)
    except Exception:  # noqa: BLE001 - 压缩失败/超时保留旧摘要
        summary = old
    summary = _append_transcript_fallback(agent, dropped, summary)
    return summary or old

def _append_transcript_fallback(agent, dropped: List[Dict[str, Any]], summary: str) -> str:
    """裁剪兜底：检索历史 transcripts，把最相关 1-2 条 user/assistant 原文拼入摘要。"""
    try:
        store = getattr(agent, "_transcripts", None)
        if store is None or len(dropped) < 2:
            return summary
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

_CONTEXT_WINDOW_RATIO = 0.9

def _model_context_window(model_id: Optional[str]) -> Optional[int]:
    """按模型配置与真实模型名解析窗口；未知时保留全局兜底。"""
    if not model_id:
        return None
    from app.models.models_config import model_context_window
    return model_context_window(model_id)

def effective_context_budget(agent, model_id: Optional[str] = None) -> int:
    """按模型窗口及配置比例整理历史，未知窗口才用全局兜底。"""
    mid = model_id
    if not mid:
        try:
            mid = agent._active_model()
        except Exception:  # noqa: BLE001
            mid = None
    window = _model_context_window(mid)
    if window:
        from app.models.models_config import get_model
        ratio = (get_model(mid) or {}).get("context_ratio")
        if type(ratio) not in (int, float) or not 0 < ratio <= 1:
            ratio = _CONTEXT_WINDOW_RATIO
        return max(1, int(window * ratio))
    return int(getattr(agent, "max_context_tokens", 60000))

def _active_is_local(agent) -> bool:
    """判定当前轮模型是否为本地 llama.cpp（其 provider.type == 'local'）。失败安全返回 False。"""
    try:
        mid = agent._active_model()
        from app.models.models_config import load_models
        cfg = load_models()
        entry = next((m for m in cfg.get("models", []) if m.get("id") == mid), None)
        if not entry:
            return False
        prov = cfg.get("providers", {}).get(entry.get("provider"), {})
        return prov.get("type") == "local"
    except Exception:  # noqa: BLE001
        return False

def _fit_local_to_budget(msgs: List[Dict[str, Any]], budget: int) -> List[Dict[str, Any]]:
    """本地硬窗口兜底：保头连续 system 前缀 + 当前请求，从最旧起按配对单元删除中间历史，
    直到 token ≤ budget。删除 assistant(tool_calls) 时连带其紧跟的配对 tool，杜绝孤儿。"""
    h = 0
    while h < len(msgs) and msgs[h].get("role") == "system":
        h += 1
    head = msgs[:h]
    body = [dict(m) for m in msgs[h:]]
    last_user = max((i for i, m in enumerate(body) if m.get("role") == "user"), default=-1)
    while last_user > 0:
        if estimate_tokens(json.dumps(head + body, ensure_ascii=False)) <= budget:
            break
        first = body[0]
        n = 1
        if first.get("role") == "assistant" and first.get("tool_calls"):
            ids = {tc.get("id") for tc in first["tool_calls"]}
            while n < len(body) and body[n].get("role") == "tool" and body[n].get("tool_call_id") in ids:
                n += 1
        if n > last_user:
            break  # 不跨越当前请求
        del body[:n]
        last_user -= n
    logger.info("[local-fit] 裁剪到预算 %s，保留 %d 条", budget, len(head) + len(body))
    return head + body

async def maybe_compress_budget(agent, state: SynapseState,
                                 msgs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """预算内保留原文；超预算时通过完整交接继续当前任务。"""
    is_local = _active_is_local(agent)
    budget = effective_context_budget(agent)
    total = estimate_tokens(json.dumps(msgs, ensure_ascii=False))
    if total <= budget:
        return msgs
    if is_local:
        return _fit_local_to_budget(msgs, budget)
    if state is not None:
        logger.info(
            f"[compress] token {total}>{budget}，创建完整交接记录"
        )
        return await _context_reset(agent, state, msgs)
    return msgs

async def _context_reset(agent, state: SynapseState,
                         msgs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """context reset + 结构化交接（2026-09-04，缺口1）。"""
    keep_recent = 10
    if len(msgs) < keep_recent + 4:
        return msgs  # 太短，重置无意义
    head_n = min(3, len(msgs))
    head = msgs[:head_n]
    body = msgs[head_n:]
    frag = "\n".join(
        f"[{m.get('role')}] {str(m.get('content') or '')}"
        for m in body
    )
    plan = ""
    try:
        plan = str(state.plan or "")
    except Exception:  # noqa: BLE001
        plan = ""
    prompt = (f"【执行计划】\n{plan or '（无）'}\n\n【对话片段】\n{frag}")
    try:
        async with asyncio.timeout(60):  # 交接是辅助操作，60s 超时防无限挂起
            r = await agent.router.chat(
                [{"role": "system", "content": SUMMARY_PROMPT},
                 {"role": "user", "content": prompt}],
                model=agent._active_model(),
            )
        handoff = (r.content or "").strip()
    except Exception:  # noqa: BLE001 - 交接失败/超时，原样返回不阻塞
        sp.set(state, "_compress_count", 0)
        return msgs
    if not handoff:
        sp.set(state, "_compress_count", 0)
        return msgs
    last_user = next((m for m in reversed(body) if m.get("role") == "user"), None)
    handoff_msg = {"role": "system",
                   "content": ("上一阶段已结束并重置上下文。以下是结构化交接产物，"
                               "请从此续跑（当前任务的新输入见后续用户消息）：\n" + handoff)}
    new_msgs = head + [handoff_msg] + ([last_user] if last_user else [])
    state.messages = repair_tool_pairs(list(new_msgs))
    sp.set(state, "_compress_count", 0)
    sp.set(state, "_ctx_reset", {
        "handoff_len": len(handoff),
        "dropped_msgs": len(body) - (1 if last_user else 0),
    })
    logger.info(f"[ctx-reset:{state.thread_id[-8:]}] 上下文重置：交接产物 {len(handoff)} 字，"
          f"丢弃 {len(body) - (1 if last_user else 0)} 条历史（当前输入保留）")
    return repair_tool_pairs(head + [handoff_msg] + ([last_user] if last_user else []))

async def restore_session(agent, thread_id: str) -> SynapseState:
    """从 SQLite saver 恢复会话（跨重启）；无记录则新建。"""
    try:
        snap = await agent.saver.load(thread_id)
        if snap is not None:
            snap.max_steps = agent.max_steps
            _pad = snap.scratchpad
            for _pk in [k for k in _pad if k.startswith("_program") and not _pad.get("_interrupt")]:
                _pad.pop(_pk, None)
            _pad.pop("_stop_lock", None)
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
    """内存会话 LRU 上限：超出 _MAX_SESSIONS 时按插入序淘汰最旧会话（保留当前 keep）。"""
    if len(agent.sessions) <= _MAX_SESSIONS:
        return
    overflow = len(agent.sessions) - _MAX_SESSIONS
    removed = 0
    for tid in list(agent.sessions.keys()):
        if removed >= overflow:
            break
        lock = getattr(agent, "_thread_locks", {}).get(tid)
        if tid != keep and not (lock and (lock.locked() or getattr(lock, "_waiters", None))):
            agent.sessions.pop(tid, None)
            saver = getattr(agent, "_step_saver", None)
            if saver is not None:
                try:
                    saver._store.pop(tid, None)
                except Exception:  # noqa: BLE001
                    pass
            for attr in ("_thread_locks", "_tool_stop_locks", "_group_failures",
                         "_cmd_fail_windows"):
                d = getattr(agent, attr, None)
                if isinstance(d, dict):
                    d.pop(tid, None)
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
        saves = agent._session_saves.setdefault(thread_id, set())
        saves.add(task)
        def finished(done):
            saves.discard(done)
            if not saves and agent._session_saves.get(thread_id) is saves:
                agent._session_saves.pop(thread_id, None)
        task.add_done_callback(finished)
    except Exception:  # noqa: BLE001 - 落盘任务创建失败不应静默
        logger.warning("persist_session 落盘任务创建失败: thread_id=%s", thread_id, exc_info=True)
