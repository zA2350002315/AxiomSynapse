"""系统 / 运维 域 HTTP 路由处理器（从 server.py 外置）：日志环、长程任务、长期记忆。

handler 签名：``def handle_xxx(h)`` / ``def handle_xxx(h, body)``；``h`` 为 server.Handler 实例，
共享状态经 ``h.svc`` 访问。GET /api/logs/stream 仍留在 Handler（SSE 长连，深度依赖 server 内部），
经路由表 lambda 委托。
"""
import logging
import time
from urllib.parse import urlparse, parse_qs

from app.memory_store import TRUSTED_SOURCES

logger = logging.getLogger("synapse_agent.api_system")


def handle_health(h):
    """GET /api/health —— 存活 / 就绪探测（scripts/serve.py、容器探针、负载均衡用）。

    与 /api/models 的区别：本端点**不触发引擎初始化**、不返回模型清单（不把配置
    详情暴露给探测方），只回答"进程活着吗 / 引擎图物化了吗 / 默认模型配了吗"。

    引擎是懒启动的（首次 /api/chat 才物化），故 ``engine="lazy"`` 是正常状态、
    不代表服务异常——就绪以能否响应本请求为准（``ok=true``）。
    """
    agent = getattr(h.svc, "AGENT", None)
    # AGENT 是 _Services 建实例时的快照引用，懒启动完成前为 None
    engine = ("ready" if (agent is not None
                          and getattr(agent, "app", None) is not None) else "lazy")
    try:
        from app.models_config import configured_default_model
        has_model = bool(configured_default_model())
    except Exception:  # noqa: BLE001 - 配置读不到不影响存活判定
        has_model = False
    # 集成模块状态
    from app.integration import get_integration_state
    _int_state = get_integration_state()
    try:
        from app.plugins import get_plugin_manager
        _pm = get_plugin_manager()
        _plugin_count = len(_pm.discover()) if _pm.plugins_dir else 0
    except Exception:
        _plugin_count = 0
    # 运行时状态
    try:
        from app.ws_manager import ws_manager
        ws_connections = ws_manager.connection_count
    except Exception:
        ws_connections = 0
    try:
        active_sessions = len(getattr(agent, "sessions", {})) if agent else 0
    except Exception:
        active_sessions = 0
    import os as _os
    h._success({
        "ok": True,
        "engine": engine,
        "has_default_model": has_model,
        "port": getattr(h.svc, "PORT", None),
        "ts": time.time(),
        "pid": _os.getpid(),
        "runtime": {
            "ws_connections": ws_connections,
            "active_sessions": active_sessions,
        },
        "integrations": {
            "replay_manager": getattr(h.svc, "replay_manager", None) is not None,
            "rag_pipeline": _int_state.get("rag_pipeline") is not None,
            "plugin_manager": _plugin_count,
            "orchestration": True,
            "observability": True,
        },
    })




def handle_context_stats(h):
    """GET /api/context/stats?thread_id=xxx —— 当前会话上下文 token 用量 + 压缩历史。

    返回：预算、当前估算 token、消息数、压缩次数、每次压缩的前后 token/压缩条数。
    无 thread_id 时返回全局预算和所有活跃会话的概览。
    """
    from app.session_io import estimate_tokens
    import json as _json
    agent = getattr(h.svc, "AGENT", None)
    budget = getattr(agent, "max_context_tokens", 60000) if agent else 60000

    _qs = parse_qs(urlparse(h.path).query)
    thread_id = _qs.get("thread_id", [""])[0]
    if not thread_id:
        # 无指定会话：返回全局概览
        sessions = getattr(agent, "sessions", {}) if agent else {}
        overview = []
        for tid, state in list(sessions.items())[:20]:
            msgs = getattr(state, "messages", []) or []
            tokens = estimate_tokens(_json.dumps(msgs, ensure_ascii=False)) if msgs else 0
            overview.append({
                "thread_id": tid[:16] + "..." if len(tid) > 16 else tid,
                "messages": len(msgs),
                "tokens": tokens,
                "compress_count": state.scratchpad.get("_compress_count", 0) if hasattr(state, "scratchpad") else 0,
            })
        h._success({
            "budget": budget,
            "active_sessions": len(sessions),
            "sessions": overview,
        })
        return

    # 指定会话：返回详细状态
    state = None
    if agent and hasattr(agent, "sessions"):
        state = agent.sessions.get(thread_id)
    if state is None:
        h._success({
            "thread_id": thread_id,
            "budget": budget,
            "current_tokens": 0,
            "usage_pct": 0,
            "message_count": 0,
            "compress_count": 0,
            "last_compress": None,
            "compress_history": [],
            "session_loaded": False,
        })
        return

    msgs = getattr(state, "messages", []) or []
    current_tokens = estimate_tokens(_json.dumps(msgs, ensure_ascii=False)) if msgs else 0
    scratch = getattr(state, "scratchpad", {}) or {}
    h._success({
        "thread_id": thread_id,
        "budget": budget,
        "current_tokens": current_tokens,
        "usage_pct": round(current_tokens / budget * 100, 1) if budget else 0,
        "message_count": len(msgs),
        "compress_count": scratch.get("_compress_count", 0),
        "last_compress": scratch.get("_last_compress"),
        "compress_history": scratch.get("_compress_history", []),
        "near_budget": current_tokens >= budget * 0.8,
    })


def handle_tool_locks(h):
    """GET /api/tool-locks —— 当前工具锁状态 + 历史度量。

    返回：当前被锁的工具（per-thread）、锁触发历史计数（failure/repeat/semantic/cleared）。
    用于诊断"工具被锁定"问题，前端诊断面板可展示。
    """
    from app.agent_engine.guard_mixin import _tool_lock_metrics
    agent = getattr(h.svc, "AGENT", None)
    current_locks = {}
    if agent and hasattr(agent, "_tool_stop_locks"):
        for tid, tool in agent._tool_stop_locks.items():
            current_locks[tid[:16] + "..." if len(tid) > 16 else tid] = tool
    # 汇总 metrics
    total_triggered = sum(m.get("failure", 0) + m.get("repeat", 0) + m.get("semantic", 0)
                          for m in _tool_lock_metrics.values())
    total_cleared = sum(m.get("cleared", 0) for m in _tool_lock_metrics.values())
    h._success({
        "current_locks": current_locks,
        "locked_count": len(current_locks),
        "metrics": _tool_lock_metrics,
        "total_triggered": total_triggered,
        "total_cleared": total_cleared,
        "active_locks": total_triggered - total_cleared,
    })


def handle_tasks(h):
    """GET /api/tasks —— 长程任务列表（multi-day 编排）。"""
    from app import tasks as tasks_lib
    q = parse_qs(urlparse(h.path).query)
    tid = (q.get("thread_id") or [""])[0]
    st = (q.get("status") or [""])[0]
    h._success({"tasks": tasks_lib.list_tasks(thread_id=tid, status=st),
                 "count": len(tasks_lib.list_tasks(thread_id=tid, status=st))})


def handle_tasks_delete(h):
    """DELETE /api/tasks?id= —— 删除长程任务。"""
    qs = parse_qs(urlparse(h.path).query)
    tid = (qs.get("id") or [""])[0]
    if not tid:
        h._error(400, "缺少 id 参数", "INVALID_PARAM")
        return
    from app import tasks as tasks_lib
    ok = tasks_lib.delete_task(tid)
    h._success({"ok": ok, "tasks": tasks_lib.list_tasks()})
def handle_memories_get(h):
    """GET /api/memories —— 长期记忆列表（记忆即决策）。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    mems = h.svc.AGENT._memory.all()
    for m in mems:
        m["created"] = time.strftime("%m-%d %H:%M", time.localtime(m["last_used"]))
    h._success({"memories": mems, "count": len(mems),
                  "link_count": h.svc.AGENT._memory.link_count()})


def handle_memories_post(h, body):
    """POST /api/memories —— 记忆反馈 / 清空。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    action = body.get("action")
    if action == "clear":
        h.svc.AGENT._memory.clear()
        h._success({"ok": True, "count": 0})
        return
    if action == "feedback":
        try:
            mem_id = int(body.get("id", -1))
            delta = float(body.get("delta", 0))
        except (TypeError, ValueError):
            h._error(400, "id/delta 必须是数字", "INVALID_PARAM")
            return
        new_score = h.svc.AGENT._memory.feedback(mem_id, delta)
        h._success({"ok": True, "id": mem_id, "score": new_score})
        return
    h._error(400, "未知操作（action: feedback|clear）", "INVALID_PARAM")


def handle_memory_brief(h):
    """GET /api/memory/brief —— 记忆摘要文档（MEMORY.md 层）+ 元信息。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    mem = h.svc.AGENT._memory
    content = mem.get_doc("brief") or ""
    ts = mem.doc_updated_at("brief")
    h._success({
        "content": content,
        "updated_at": time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "",
    })


def handle_memory_brief_post(h, body):
    """POST /api/memory/brief —— 保存用户编辑的摘要文档。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    content = str((body or {}).get("content") or "").strip()
    if not content:
        h._error(400, "内容不能为空", "INVALID_PARAM")
        return
    h.svc.AGENT._memory.set_doc(content[:2000])
    h._success({"ok": True})
def handle_memory_brief_regen(h, body=None):
    """POST /api/memory/brief/regen —— LLM 从 user 记忆蒸馏重建摘要（后台执行）。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    import asyncio as _aio
    from app.bootstrap import _LOOP
    # 2026-09-05 修复：原先从不取 future 结果，LLM 抛错被静默吞掉（摘要空白且无反馈）。
    # 现加 done-callback 记录异常，便于观测。
    def _on_regen_done(fut):
        try:
            fut.result()
        except Exception as exc:  # noqa: BLE001
            logger.warning("记忆摘要蒸馏后台任务失败：%s", exc)
    fut = _aio.run_coroutine_threadsafe(h.svc.AGENT._regen_brief_doc(), _LOOP)
    fut.add_done_callback(_on_regen_done)
    h._json(202, {"ok": True, "hint": "蒸馏已在后台执行，几秒后重新打开面板查看"})


def handle_memory_scenes(h):
    """GET /api/memory/scenes —— 会话流水（scenes 时间线，只读审计）。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    rows = h.svc.AGENT._memory.list_scenes(limit=50)
    import time as _t
    out = [{
        "id": r["id"],
        "thread_id": r["thread_id"],
        "digest": r["digest"],
        "when": _t.strftime("%m-%d %H:%M", _t.localtime(r["created_at"])),
    } for r in rows]
    h._success({"scenes": out, "total": len(out)})
def handle_memories_delete(h):
    """DELETE /api/memories?id= —— 强制淘汰单条记忆。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    qs = parse_qs(urlparse(h.path).query)
    try:
        mem_id = int((qs.get("id") or ["-1"])[0])
    except ValueError:
        h._error(400, "id 必须是数字", "INVALID_PARAM")
        return
    # 2026-09-04：用户点"删除" = 物理删除（feedback(-1000) 只是软撤回，
    # 列表还显示"已撤回"——用户感知为"删不掉"）
    removed = h.svc.AGENT._memory.hard_delete(mem_id)
    h._success({"ok": True, "removed": removed, "id": mem_id})
# ============================================================================
# 超级进化记忆 · 统一检索 API（FR-2.3）：一次拿经验记忆 + 原文存档两类结果
# ============================================================================

def handle_search(h):
    """GET /api/search?q=<关键词>&k=<条数> —— 同时搜经验记忆（memories）与原文存档（transcripts）。

    - memories：走现有轻量相关性检索（LIKE + score），仅可信来源（user/agent），注入级结论。
    - transcripts：走 FTS5 全文检索（trigram 中文按字符匹配），返回原文片段 + 会话上下文。
    返回 {query, memories, transcripts, total:{memories, transcripts}}。
    """
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    qs = parse_qs(urlparse(h.path).query)
    q = (qs.get("q") or [""])[0].strip()
    try:
        k = int((qs.get("k") or ["5"])[0])
    except ValueError:
        k = 5
    k = max(1, min(k, 20))
    agent = h.svc.AGENT
    memories = agent._memory.search(q, k=k, sources=TRUSTED_SOURCES) if q else []
    transcripts = agent._transcripts.search_transcripts(q, k=k) if q else []
    # 前端/调用方友好：memories 加可读时间
    for m in memories:
        m["created"] = time.strftime("%m-%d %H:%M", time.localtime(m.get("last_used", 0)))
    h._success({
        "query": q,
        "memories": memories,
        "transcripts": transcripts,
        "total": {"memories": len(memories), "transcripts": len(transcripts)},
    })


# ============================================================================
# M2/M3: 纠错回路 + 关联图谱 API（设计 docs/memory_architecture_design.md §10）
# ============================================================================

def handle_memory_retract(h, body):
    """POST /api/memory/retract —— 撤回一条记忆（被证伪/过期）。body: {id, superseded_by?}。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err}); return
    try:
        mem_id = int(body.get("id", -1))
    except (TypeError, ValueError):
        h._error(400, "id 必须是数字", "INVALID_PARAM"); return
    ok = h.svc.AGENT._memory.retract(mem_id, superseded_by=body.get("superseded_by"))
    h._success({"ok": ok, "id": mem_id, "status": "retracted"})
def handle_memory_reinstate(h, body):
    """POST /api/memory/reinstate —— 恢复一条被撤回的记忆（纠错被推翻）。body: {id}。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err}); return
    try:
        mem_id = int(body.get("id", -1))
    except (TypeError, ValueError):
        h._error(400, "id 必须是数字", "INVALID_PARAM"); return
    ok = h.svc.AGENT._memory.reinstate(mem_id)
    h._success({"ok": ok, "id": mem_id, "status": "active"})
def handle_memory_link(h, body):
    """POST /api/memory/link —— 建关联。body: {from_id, to_id, relation?, weight?}。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err}); return
    try:
        from_id = int(body.get("from_id", -1)); to_id = int(body.get("to_id", -1))
    except (TypeError, ValueError):
        h._error(400, "from_id/to_id 必须是数字", "INVALID_PARAM"); return
    if from_id < 0 or to_id < 0:
        h._error(400, "缺少 from_id/to_id", "INVALID_PARAM"); return
    ok = h.svc.AGENT._memory.link(from_id, to_id,
                                  relation=str(body.get("relation", "related")),
                                  weight=float(body.get("weight", 1.0)))
    h._success({"ok": ok, "from_id": from_id, "to_id": to_id})
def handle_memory_links_get(h):
    """GET /api/memory/links?mem_id= —— 查某记忆的关联边 + 邻接记忆（含被撤回，显式纠错脉络）。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err}); return
    from urllib.parse import urlparse, parse_qs
    qs = parse_qs(urlparse(h.path).query)
    try:
        mem_id = int((qs.get("mem_id") or ["-1"])[0])
    except ValueError:
        h._error(400, "mem_id 必须是数字", "INVALID_PARAM"); return
    mem = h.svc.AGENT._memory
    h._success({"mem_id": mem_id, "links": mem.links_for(mem_id),
                  "related": mem.related(mem_id, k=10, include_retracted=True)})


def handle_memory_rebuild_links(h, body=None):
    """POST /api/memory/rebuild-links —— 手动全量重建共现关联图（M3 自动建链触发）。

    body 可选：{threshold?: float, max_per_node?: int}。返回 {checked, links}（links=-1 表示被节流跳过）。
    """
    body = body or {}
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err}); return
    try:
        threshold = float(body["threshold"]) if "threshold" in body else None
        max_per_node = int(body["max_per_node"]) if "max_per_node" in body else None
    except (TypeError, ValueError):
        h._error(400, "threshold/max_per_node 类型错误", "INVALID_PARAM"); return
    res = h.svc.AGENT._memory.rebuild_links(threshold=threshold, max_per_node=max_per_node, force=True)
    h._success({"ok": True, **res})
# ============================================================================
# P1: 用户画像层 API（设计 docs/memory_architecture_design.md §3.4）
# ============================================================================

# 前端展示用 facet 标签（与 memory_store._PROFILE_SYNTH_PROMPT 对齐）
_PROFILE_LABELS = {
    "role": "角色",
    "style": "沟通风格",
    "decision_mode": "决策偏好",
    "taboo": "禁忌/强约束",
    "expertise": "专业领域",
}
_PROFILE_FACETS = ("role", "style", "decision_mode", "taboo", "expertise")


def handle_synthesize_post(h, body):
    """POST /api/memory/synthesize —— 手动触发画像合成（调试 / 兜底）。

    用 agent.router.chat 作 llm_fn（廉价模型即可，此处复用主模型，由路由选择）。
    合成失败不影响主流程——返回错误明细，前端提示。
    """
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    force = bool(body.get("force", False))
    agent = h.svc.AGENT

    def _llm(prompt: str) -> str:
        try:
            r = h.svc.run_async(agent.router.chat(
                [{"role": "user", "content": prompt}],
                model=agent.model,
            ))
            return (r.content or "") if r else ""
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[profile] 合成 LLM 失败: {type(exc).__name__}: {exc}")
            return ""

    try:
        result = agent._memory.synthesize_profile(_llm, force=force)
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"合成异常: {type(exc).__name__}: {exc}", "INTERNAL_ERROR")
        return
    h._success(result)
def handle_feedback_post(h, body):
    """POST /api/feedback —— 消息点赞/点踩：落库（learning 字段为响应兼容占位）。

    body: {thread_id, msg_index, verdict("up"|"down"), content?, model?}
    """
    from app import feedback

    tid = body.get("thread_id")
    idx = body.get("msg_index")
    verdict = body.get("verdict")
    if tid is None or idx is None or verdict not in ("up", "down"):
        h._error(400, "需要 thread_id / msg_index / verdict(up|down)", "INVALID_PARAM")
        return
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        h._error(400, "msg_index 必须是整数", "INVALID_PARAM")
        return

    entry = feedback.record(str(tid), idx, verdict,
                            content=body.get("content") or "", model=body.get("model") or "")

    learning: dict = {"verdict": verdict, "attributed": False, "edges": []}
    h._success({"ok": True, "entry": entry, "counts": feedback.counts(), "learning": learning})
def handle_feedback_get(h):
    """GET /api/feedback —— 反馈统计（up/down 计数 + 最近条目）。"""
    from app import feedback
    q = parse_qs(urlparse(h.path).query)
    try:
        limit = min(max(1, int((q.get("limit") or ["50"])[0])), 200)
    except ValueError:
        limit = 50
    h._success({"counts": feedback.counts(), "recent": feedback.recent(limit)})
# ============================================================================
# 可观测性 - 会话回放接口
# ============================================================================

def _get_replay_manager():
    """获取回放管理器：优先集成状态，都没有则按需初始化（不依赖首次聊天触发 ensure_agent）。"""
    from app.integration import get_integration_state
    mgr = get_integration_state().get("replay_manager")
    if mgr is not None:
        return mgr
    try:
        from app.session_replay import get_replay_manager
        import os
        mgr = get_replay_manager(storage_dir=os.environ.get("SA_REPLAY_DIR", "./data/replays"))
        get_integration_state()["replay_manager"] = mgr
        return mgr
    except Exception:
        return None


def handle_replays(h):
    """GET /api/replays —— 列出会话回放记录（支持分页和搜索）。

    参数：
    - page: 页码（默认 1）
    - page_size: 每页数量（默认 50）
    - q: 搜索关键词（可选）
    - limit: 兼容旧参数（默认 50）
    """
    replay_mgr = _get_replay_manager()
    if replay_mgr is None:
        h._error(503, "会话回放未启用", "SERVICE_UNAVAILABLE")
        return
    try:
        q = parse_qs(urlparse(h.path).query)
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(500, max(1, int((q.get("page_size") or ["50"])[0])))
        search = (q.get("q") or [""])[0].lower()
        session_ids = replay_mgr.list_sessions()
        # 搜索过滤（先获取所有会话的基本信息）
        all_sessions = []
        for sid in session_ids:
            s = replay_mgr.get_session(sid)
            if s is not None:
                all_sessions.append(s.to_dict() if hasattr(s, "to_dict") else str(s))
        if search:
            all_sessions = [s for s in all_sessions if search in str(s).lower()]
        total = len(all_sessions)
        # 分页
        start = (page - 1) * page_size
        end = start + page_size
        page_sessions = all_sessions[start:end]
        h._success({
            "sessions": page_sessions,
            "count": len(page_sessions),
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_replay_detail(h, rest=""):
    """GET /api/replays/{thread_id} —— 获取单个会话回放详情。
    rest: FastAPI 前缀路由传入的路径后缀（legacy server 不传，兼容默认空）。"""
    replay_mgr = _get_replay_manager()
    if replay_mgr is None:
        h._error(503, "会话回放未启用", "SERVICE_UNAVAILABLE")
        return
    thread_id = rest or h.path.rsplit("/", 1)[-1]
    try:
        session = replay_mgr.get_session(thread_id)
        if session is None:
            h._error(404, "会话不存在", "NOT_FOUND")
            return
        h._success(session.to_dict() if hasattr(session, "to_dict") else session)
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_replay_delete(h, rest=""):
    """DELETE /api/replays/{thread_id} —— 删除会话回放记录。"""
    replay_mgr = _get_replay_manager()
    if replay_mgr is None:
        h._error(503, "会话回放未启用", "SERVICE_UNAVAILABLE")
        return
    thread_id = rest or h.path.rsplit("/", 1)[-1]
    try:
        success = replay_mgr.delete_session(thread_id)
        if not success:
            h._error(404, "会话不存在", "NOT_FOUND")
            return
        h._success({"thread_id": thread_id, "deleted": True})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_replay_prefix_delete(h, remaining: str):
    """DELETE /api/replays/{thread_id} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少会话 ID", "INVALID_PARAM")
        return
    # 直接调用 delete，让它从 h.path 提取 ID
    handle_replay_delete(h)


# ============================================================================
# 评估框架接口
# ============================================================================

def handle_eval_datasets(h):
    """GET /api/eval/datasets —— 列出评估数据集。"""
    try:
        import os
        from pathlib import Path
        datasets_dir = Path("data") / "eval_datasets"
        datasets = []
        if datasets_dir.exists():
            for f in datasets_dir.glob("*.jsonl"):
                datasets.append({"name": f.stem, "path": str(f), "size": f.stat().st_size})
        h._success({"datasets": datasets, "count": len(datasets),
                      "note": "数据集存储于 data/eval_datasets/，可用 app.eval.dataset.EvalDataset 创建"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_eval_run(h, body):
    """POST /api/eval/run —— 运行评估任务。

    参数：
    - dataset_name: 数据集名称（可选，默认使用示例数据集）
    - scorer_type: 评分器类型（rule/llm/human，默认 rule）
    - agent_type: 使用的 agent（real/echo，默认 real）
    - max_samples: 最大样本数（可选，默认全部）
    - max_concurrent: 最大并发数（默认 4）
    """
    import json
    import time
    from pathlib import Path
    try:
        from app.eval.dataset import create_example_dataset, EvalDataset
        from app.eval.runner import run_evaluation

        dataset_name = body.get("dataset_name")
        scorer_type = body.get("scorer_type", "rule")
        agent_type = body.get("agent_type", "real")
        max_samples = body.get("max_samples")
        max_concurrent = int(body.get("max_concurrent", 4))

        # 加载数据集
        if dataset_name:
            dataset_path = Path("data") / "eval_datasets" / f"{dataset_name}.jsonl"
            if not dataset_path.exists():
                h._error(404, f"数据集不存在: {dataset_name}", "NOT_FOUND")
                return
            dataset = EvalDataset.load(str(dataset_path))
        else:
            dataset = create_example_dataset()

        # 限制样本数（通过 run_evaluation 的 limit 参数传递）

        # 选择 agent
        if agent_type == "echo":
            def agent_fn(query: str) -> str:
                return f"示例回复: {query}"
        else:
            # 使用真实 agent
            err = h.svc.ensure_agent()
            if err:
                h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
                return
            agent = h.svc.AGENT

            def agent_fn(query: str) -> str:
                import asyncio
                try:
                    result = asyncio.run(agent.run(f"eval_{int(time.time())}", query))
                    return result.get("reply", "") or str(result)
                except Exception as e:
                    return f"[agent error] {e}"

        # 运行评估
        report = run_evaluation(
            agent_fn=agent_fn,
            dataset=dataset,
            scorer_type=scorer_type,
            max_concurrent=max_concurrent,
            limit=max_samples if max_samples and max_samples > 0 else None,
        )

        # 自动保存报告
        reports_dir = Path("data") / "eval_reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        report_name = f"{dataset_name or 'example'}_{int(time.time())}"
        report_path = reports_dir / f"{report_name}.json"
        report_dict = report.to_dict() if hasattr(report, "to_dict") else {"result": str(report)}
        report_dict["meta"] = {
            "dataset_name": dataset_name or "example",
            "scorer_type": scorer_type,
            "agent_type": agent_type,
            "sample_count": dataset.sample_count,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        }
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report_dict, f, ensure_ascii=False, indent=2)

        h._success({
            "ok": True,
            "report": report_dict,
            "saved_to": str(report_path),
            "report_name": report_name,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_report_detail(h, report_name):
    """GET /api/eval/reports/{name} —— 查看单个评估报告详情。"""
    from pathlib import Path
    try:
        report_path = Path("data") / "eval_reports" / f"{report_name}.json"
        if not report_path.exists():
            h._error(404, f"报告不存在: {report_name}", "NOT_FOUND")
            return
        with open(report_path, "r", encoding="utf-8") as f:
            report = json.load(f)
        h._success({"report": report, "name": report_name})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_dataset_create(h, body):
    """POST /api/eval/datasets —— 创建/上传评估数据集。

    参数：
    - name: 数据集名称
    - description: 描述（可选）
    - samples: 样本列表 [{id, input, expected_output, category, tags}]
    """
    import json
    from pathlib import Path
    try:
        name = body.get("name", "")
        if not name:
            h._error(400, "缺少 name 字段", "INVALID_PARAM")
            return
        samples = body.get("samples", [])
        if not samples:
            h._error(400, "缺少 samples 字段", "INVALID_PARAM")
            return

        datasets_dir = Path("data") / "eval_datasets"
        datasets_dir.mkdir(parents=True, exist_ok=True)
        dataset_path = datasets_dir / f"{name}.jsonl"

        with open(dataset_path, "w", encoding="utf-8") as f:
            for i, sample in enumerate(samples):
                sample.setdefault("id", f"{name}_{i}")
                f.write(json.dumps(sample, ensure_ascii=False) + "\n")

        h._success({
            "name": name,
            "sample_count": len(samples),
            "path": str(dataset_path),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_datasets_list(h):
    """GET /api/eval/datasets —— 列出评估数据集（分页、搜索）。"""
    from pathlib import Path
    try:
        q = parse_qs(urlparse(h.path).query)
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(100, max(1, int((q.get("page_size") or ["20"])[0])))
        search = (q.get("q") or [""])[0]

        datasets_dir = Path("data") / "eval_datasets"
        datasets = []
        if datasets_dir.exists():
            for f in datasets_dir.glob("*.jsonl"):
                name = f.stem
                if search and search.lower() not in name.lower():
                    continue
                # 统计样本数
                sample_count = 0
                try:
                    with open(f, "r", encoding="utf-8") as fp:
                        sample_count = sum(1 for _ in fp)
                except Exception:
                    pass
                datasets.append({
                    "name": name,
                    "path": str(f),
                    "size": f.stat().st_size,
                    "sample_count": sample_count,
                    "created_at": f.stat().st_ctime,
                })

        total = len(datasets)
        start = (page - 1) * page_size
        end = start + page_size
        page_datasets = datasets[start:end]

        h._success({
            "items": page_datasets,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_report_delete(h, report_name: str):
    """DELETE /api/eval/reports/{name} —— 删除评估报告。"""
    from pathlib import Path
    try:
        report_path = Path("data") / "eval_reports" / f"{report_name}.json"
        if not report_path.exists():
            h._error(404, f"报告不存在: {report_name}", "NOT_FOUND")
            return
        report_path.unlink()
        h._success({"name": report_name, "deleted": True})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_dataset_delete(h, dataset_name: str):
    """DELETE /api/eval/datasets/{name} —— 删除评估数据集。"""
    from pathlib import Path
    try:
        dataset_path = Path("data") / "eval_datasets" / f"{dataset_name}.jsonl"
        if not dataset_path.exists():
            h._error(404, f"数据集不存在: {dataset_name}", "NOT_FOUND")
            return
        dataset_path.unlink()
        h._success({"name": dataset_name, "deleted": True})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "EVAL_ERROR")


def handle_eval_reports_prefix_get(h, remaining: str):
    """GET /api/eval/reports/{name} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少报告名称", "INVALID_PARAM")
        return
    handle_eval_report_detail(h, parts[0])


def handle_eval_reports_prefix_delete(h, remaining: str):
    """DELETE /api/eval/reports/{name} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少报告名称", "INVALID_PARAM")
        return
    handle_eval_report_delete(h, parts[0])


def handle_eval_datasets_prefix_delete(h, remaining: str):
    """DELETE /api/eval/datasets/{name} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少数据集名称", "INVALID_PARAM")
        return
    handle_eval_dataset_delete(h, parts[0])


def handle_eval_reports(h):
    """GET /api/eval/reports —— 列出评估报告（支持分页和搜索）。

    参数：
    - page: 页码（默认 1）
    - page_size: 每页数量（默认 50）
    - q: 搜索关键词（可选）
    """
    try:
        from pathlib import Path
        q = parse_qs(urlparse(h.path).query)
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(500, max(1, int((q.get("page_size") or ["50"])[0])))
        search = (q.get("q") or [""])[0].lower()
        reports_dir = Path("data") / "eval_reports"
        reports = []
        if reports_dir.exists():
            for f in reports_dir.glob("*.json"):
                reports.append({"name": f.stem, "path": str(f), "size": f.stat().st_size})
        # 搜索过滤
        if search:
            reports = [r for r in reports if search in r["name"].lower()]
        total = len(reports)
        # 分页
        start = (page - 1) * page_size
        end = start + page_size
        page_reports = reports[start:end]
        h._success({
            "reports": page_reports,
            "count": len(page_reports),
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


# ============================================================================
# 性能监控接口
# ============================================================================

def handle_performance_status(h):
    """GET /api/performance —— 性能组件状态（缓存/连接池）。"""
    try:
        from app.performance import get_cache_stats, get_pool_stats
        h._success({
            "cache": get_cache_stats(),
            "pool": get_pool_stats(),
        })
    except Exception as exc:  # noqa: BLE001
        h._success({"cache": {}, "pool": {}, "note": str(exc)})
# ============================================================================
# 安全合规接口
# ============================================================================

def handle_security_rbac(h):
    """GET /api/security/rbac —— RBAC 角色与权限列表。"""
    try:
        from app.security.rbac import get_rbac_manager
        mgr = get_rbac_manager()
        roles = [{"name": r.name, "permissions": list(r.permissions)} for r in mgr.list_roles()]
        h._success({"roles": roles, "count": len(roles)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_security_api_keys(h):
    """GET /api/security/api-keys —— API 密钥列表（仅返回元信息，不返回密钥本身）。"""
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        keys = [k.to_dict() if hasattr(k, "to_dict") else vars(k) for k in mgr.list_keys()]
        h._success({"keys": keys, "count": len(keys)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


def handle_security_api_key_create(h, body):
    """POST /api/security/api-keys —— 创建新 API 密钥（明文仅此次返回）。

    参数：
    - name: 密钥名称
    - user_id: 用户 ID（默认 "default"）
    - expires_in_days: 过期天数（可选，None=永不过期）
    - rate_limit: 速率限制（默认 100）
    - daily_limit: 日限制（默认 10000）
    - metadata: 元数据（可选）
    """
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        name = body.get("name", "")
        if not name:
            h._error(400, "缺少 name 字段", "INVALID_PARAM")
            return
        user_id = body.get("user_id", "default")
        expires_in_days = body.get("expires_in_days")
        rate_limit = int(body.get("rate_limit", 100))
        daily_limit = int(body.get("daily_limit", 10000))
        metadata = body.get("metadata", {})

        key_id, plaintext = mgr.generate_key(
            name=name,
            user_id=user_id,
            expires_in_days=expires_in_days,
            rate_limit=rate_limit,
            daily_limit=daily_limit,
            metadata=metadata,
        )
        key_info = mgr.get_key(key_id)
        h._success({
            "ok": True,
            "key_id": key_id,
            "plaintext": plaintext,  # 明文仅此次返回
            "key_info": key_info.to_dict() if hasattr(key_info, "to_dict") else vars(key_info),
            "warning": "明文密钥仅此次返回，请妥善保存，之后无法再次获取",
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


def handle_security_api_key_delete(h, key_id):
    """DELETE /api/security/api-keys/{id} —— 删除 API 密钥。"""
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        if mgr.delete_key(key_id):
            h._success({"ok": True, "deleted": key_id})
        else:
            h._error(404, f"密钥不存在: {key_id}", "NOT_FOUND")
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


def handle_security_api_key_prefix_post(h, body, remaining: str):
    """POST /api/security/api-keys/{id}/rotate|update —— 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if len(parts) < 2:
        h._error(404, "不支持的操作", "NOT_FOUND")
        return
    key_id = parts[0]
    action = parts[1]
    if action == "rotate":
        handle_security_api_key_rotate(h, key_id)
    elif action == "update":
        handle_security_api_key_update(h, key_id, body or {})
    else:
        h._error(404, f"不支持的操作: {action}", "NOT_FOUND")


def handle_security_api_key_rotate(h, key_id):
    """POST /api/security/api-keys/{id}/rotate —— 轮换 API 密钥（撤销旧密钥，生成新密钥）。"""
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        result = mgr.rotate_key(key_id)
        if result is None:
            h._error(404, f"密钥不存在: {key_id}", "NOT_FOUND")
            return
        new_key_id, new_plaintext = result
        new_key_info = mgr.get_key(new_key_id)
        h._success({
            "old_key_id": key_id,
            "new_key_id": new_key_id,
            "new_plaintext": new_plaintext,  # 明文仅此次返回
            "new_key_info": new_key_info.to_dict() if hasattr(new_key_info, "to_dict") else vars(new_key_info),
            "warning": "旧密钥已撤销，新明文密钥仅此次返回，请妥善保存",
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


def handle_security_api_key_update(h, key_id, body):
    """PUT /api/security/api-keys/{id} —— 更新 API 密钥元数据。

    可更新字段：name, rate_limit, daily_limit, metadata
    """
    try:
        from app.security.api_keys import get_api_key_manager
        mgr = get_api_key_manager()
        update_fields = {}
        if "name" in body:
            update_fields["name"] = body["name"]
        if "rate_limit" in body:
            update_fields["rate_limit"] = int(body["rate_limit"])
        if "daily_limit" in body:
            update_fields["daily_limit"] = int(body["daily_limit"])
        if "metadata" in body:
            update_fields["metadata"] = body["metadata"]

        if not update_fields:
            h._error(400, "没有提供要更新的字段", "INVALID_PARAM")
            return

        updated = mgr.update_key(key_id, **update_fields)
        if updated is None:
            h._error(404, f"密钥不存在: {key_id}", "NOT_FOUND")
            return
        h._success({
            "key": updated.to_dict() if hasattr(updated, "to_dict") else vars(updated),
            "updated_fields": list(update_fields.keys()),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


def handle_security_api_key_prefix_update(h, remaining: str, body):
    """PUT /api/security/api-keys/{id} —— 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少密钥 ID", "INVALID_PARAM")
        return
    handle_security_api_key_update(h, parts[0], body)


def handle_security_audit(h):
    """GET /api/security/audit —— 审计日志查询（支持分页和搜索）。

    参数：
    - page: 页码（默认 1）
    - page_size: 每页数量（默认 50）
    - q: 搜索关键词（可选）
    - limit: 兼容旧参数（默认 50）
    """
    try:
        from app.security.audit_log import AuditLogger
        q = parse_qs(urlparse(h.path).query)
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(500, max(1, int((q.get("page_size") or ["50"])[0])))
        search = (q.get("q") or [""])[0].lower()
        limit = int((q.get("limit") or [str(page_size)])[0])
        logger = AuditLogger()
        logs = logger.query(limit=page * page_size)
        # 搜索过滤
        if search:
            logs = [log for log in logs if search in str(log).lower()]
        total = len(logs)
        # 分页
        start = (page - 1) * page_size
        end = start + page_size
        page_logs = logs[start:end]
        h._success({
            "logs": page_logs,
            "count": len(page_logs),
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_security_audit_cleanup(h, body):
    """POST /api/security/audit/cleanup —— 清理旧审计日志。

    参数：
    - days: 保留天数（默认 30）
    - clear_all: 是否清空所有（默认 false，慎用）
    """
    try:
        from app.security.audit_log import get_audit_logger
        logger = get_audit_logger()
        days = int(body.get("days", 30))
        clear_all = bool(body.get("clear_all", False))

        if clear_all:
            deleted = logger.clear_all()
            h._success({
                "deleted": deleted,
                "clear_all": True,
                "message": f"已清空所有 {deleted} 条审计日志",
            })
        else:
            deleted = logger.cleanup(days=days)
            h._success({
                "deleted": deleted,
                "days": days,
                "message": f"已清理 {deleted} 条 {days} 天前的审计日志",
            })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "SECURITY_ERROR")


# ============================================================================
# 类型安全 / Schema 接口
# ============================================================================

def handle_schema_validate(h, body):
    """POST /api/schema/validate —— 校验 JSON 数据是否符合 Schema。"""
    data = body.get("data", "")
    schema = body.get("schema", {})
    if not data:
        h._error(400, "缺少 data 字段", "INVALID_PARAM")
        return
    if not schema:
        h._error(400, "缺少 schema 字段", "INVALID_PARAM")
        return
    try:
        from app.schema.validator import validate_json
        result = validate_json(data if isinstance(data, str) else str(data), schema)
        # 将 ValidationError 对象转换为可序列化的字典
        errors = []
        if hasattr(result, "errors") and result.errors:
            for e in result.errors:
                if hasattr(e, "field") and hasattr(e, "message"):
                    errors.append({"field": e.field, "message": e.message})
                elif isinstance(e, dict):
                    errors.append(e)
                else:
                    errors.append(str(e))
        warnings = []
        if hasattr(result, "warnings") and result.warnings:
            for w in result.warnings:
                if hasattr(w, "field") and hasattr(w, "message"):
                    warnings.append({"field": w.field, "message": w.message})
                elif isinstance(w, dict):
                    warnings.append(w)
                else:
                    warnings.append(str(w))
        h._success({
            "valid": result.valid if hasattr(result, "valid") else True,
            "errors": errors,
            "warnings": warnings,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_schema_typescript(h, body):
    """POST /api/schema/typescript —— 从 JSON Schema 生成 TypeScript 类型定义。"""
    schemas = body.get("schemas", {})
    if not schemas:
        h._error(400, "缺少 schemas 字段", "INVALID_PARAM")
        return
    try:
        from app.schema.type_generator import generate_types_from_schemas
        types = generate_types_from_schemas(schemas)
        h._success({"types": types, "count": len(schemas)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


# ============================================================================
# 错误处理接口
# ============================================================================

def handle_error_categories(h):
    """GET /api/errors/categories —— 列出错误分类体系。"""
    try:
        from app.errors import ErrorCategory
        categories = [{"name": c.name, "value": c.value, "retryable": c.name in ("TRANSIENT",)} for c in ErrorCategory]
        h._success({"categories": categories, "count": len(categories)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_error_codes(h):
    """GET /api/errors/codes —— 列出错误代码列表。"""
    try:
        from app.errors import ErrorCode
        codes = [{"name": c.name, "value": c.value} for c in ErrorCode]
        h._success({"codes": codes, "count": len(codes)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_error_classify(h, body):
    """POST /api/errors/classify —— 分类一个异常错误。"""
    error_type = body.get("error_type", "")
    error_message = body.get("error_message", "")
    if not error_type:
        h._error(400, "缺少 error_type 字段", "INVALID_PARAM")
        return
    try:
        from app.errors import classify_error, is_retryable
        # 构造一个模拟异常来分类
        try:
            exc = type(error_type, (Exception,), {})(error_message)
        except Exception:
            exc = Exception(error_message)
        category = classify_error(exc)
        retryable = is_retryable(exc)
        h._success({
            "error_type": error_type,
            "category": category.value if hasattr(category, "value") else str(category),
            "retryable": retryable,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")



# ============================================================================
# Durable Execution（持久化执行）接口
# ============================================================================

def handle_durable_create_task(h, body):
    """POST /api/durable/tasks —— 创建并提交后台任务。

    参数：
    - name: 任务名称（必需）
    - input: 任务输入数据（必需）
    - thread_id: 关联的会话线程 ID（可选）
    - description: 任务描述（可选）
    - metadata: 元数据（可选）
    """
    try:
        from app.durable_execution import get_task_executor
        name = body.get("name", "")
        input_data = body.get("input", {})
        if not name:
            h._error(400, "缺少 name 字段", "INVALID_PARAM")
            return
        if not isinstance(input_data, dict):
            h._error(400, "input 必须是对象", "INVALID_PARAM")
            return

        executor = get_task_executor()
        task = h.svc.run_async(executor.submit_task(
            name=name,
            input_data=input_data,
            thread_id=body.get("thread_id", ""),
            description=body.get("description", ""),
            metadata=body.get("metadata"),
        ))
        h._success({"task": task.to_dict(), "message": "任务已提交到后台执行"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_list_tasks(h):
    """GET /api/durable/tasks —— 列出任务（支持分页、状态过滤、搜索）。

    参数：
    - status: 状态过滤（pending/running/paused/completed/failed/cancelled）
    - thread_id: 线程 ID 过滤
    - page: 页码（默认 1）
    - page_size: 每页数量（默认 20）
    - q: 搜索关键词（匹配名称和描述）
    """
    try:
        from app.durable_execution import get_task_manager, TaskStatus
        q = parse_qs(urlparse(h.path).query)
        status_str = (q.get("status") or [""])[0]
        status = TaskStatus(status_str) if status_str else None
        thread_id = (q.get("thread_id") or [""])[0]
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(100, max(1, int((q.get("page_size") or ["20"])[0])))
        search = (q.get("q") or [""])[0]

        tm = get_task_manager()
        tasks, total = tm.list_tasks(
            status=status,
            thread_id=thread_id or None,
            page=page,
            page_size=page_size,
            q=search,
        )
        h._success({
            "tasks": [t.to_dict() for t in tasks],
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_task_detail(h, task_id: str):
    """GET /api/durable/tasks/{id} —— 获取任务详情。"""
    try:
        from app.durable_execution import get_task_manager
        tm = get_task_manager()
        task = tm.get_task(task_id)
        if task is None:
            h._error(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return
        h._success({"task": task.to_dict()})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_resume_task(h, task_id: str):
    """POST /api/durable/tasks/{id}/resume —— 恢复暂停或失败的任务。"""
    try:
        from app.durable_execution import get_task_executor
        executor = get_task_executor()
        task = h.svc.run_async(executor.resume_task(task_id))
        if task is None:
            h._error(400, f"任务无法恢复（不存在或状态不允许）: {task_id}", "INVALID_STATE")
            return
        h._success({"task": task.to_dict(), "message": "任务已恢复执行"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_cancel_task(h, task_id: str):
    """POST /api/durable/tasks/{id}/cancel —— 取消任务。"""
    try:
        from app.durable_execution import get_task_executor
        executor = get_task_executor()
        success = executor.cancel_task(task_id)
        if not success:
            h._error(400, f"任务无法取消（不存在或已终态）: {task_id}", "INVALID_STATE")
            return
        h._success({"task_id": task_id, "message": "任务已取消"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_delete_task(h, task_id: str):
    """DELETE /api/durable/tasks/{id} —— 删除任务及其检查点和事件。"""
    try:
        from app.durable_execution import get_task_manager
        tm = get_task_manager()
        success = tm.delete_task(task_id)
        if not success:
            h._error(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return
        h._success({"task_id": task_id, "message": "任务已删除"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_list_checkpoints(h, task_id: str):
    """GET /api/durable/tasks/{id}/checkpoints —— 列出任务的检查点。"""
    try:
        from app.durable_execution import get_task_manager
        tm = get_task_manager()
        task = tm.get_task(task_id)
        if task is None:
            h._error(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return
        checkpoints = tm.list_checkpoints(task_id, limit=100)
        h._success({
            "checkpoints": [c.to_dict() for c in checkpoints],
            "count": len(checkpoints),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_list_events(h, task_id: str):
    """GET /api/durable/tasks/{id}/events —— 列出任务的执行事件（事件溯源）。"""
    try:
        from app.durable_execution import get_task_manager
        tm = get_task_manager()
        task = tm.get_task(task_id)
        if task is None:
            h._error(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return
        events = tm.list_events(task_id, limit=500)
        h._success({
            "events": [e.to_dict() for e in events],
            "count": len(events),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_recover(h, body):
    """POST /api/durable/recover —— 恢复所有未完成任务（启动时调用）。

    扫描所有非终态任务，将 RUNNING 状态的任务重置为 PENDING（因为进程重启了），
    然后重新提交执行。
    """
    try:
        from app.durable_execution import get_task_executor
        executor = get_task_executor()
        recovered = h.svc.run_async(executor.recover_on_startup())
        h._success({"recovered": recovered, "message": f"已恢复 {recovered} 个未完成任务"})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_prefix_get(h, remaining: str):
    """GET /api/durable/tasks/{id}/... 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少任务 ID", "INVALID_PARAM")
        return
    task_id = parts[0]
    if len(parts) == 1:
        handle_durable_task_detail(h, task_id)
    elif parts[1] == "checkpoints":
        handle_durable_list_checkpoints(h, task_id)
    elif parts[1] == "events":
        handle_durable_list_events(h, task_id)
    else:
        h._error(404, f"未知路径: {remaining}", "NOT_FOUND")


def handle_durable_prefix_post(h, body, remaining: str):
    """POST /api/durable/tasks/{id}/... 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少任务 ID", "INVALID_PARAM")
        return
    task_id = parts[0]
    if len(parts) < 2:
        h._error(400, "缺少操作", "INVALID_PARAM")
        return
    action = parts[1]
    if action == "resume":
        handle_durable_resume_task(h, task_id)
    elif action == "cancel":
        handle_durable_cancel_task(h, task_id)
    elif action == "update":
        handle_durable_update_task(h, task_id, body or {})
    else:
        h._error(404, f"未知操作: {action}", "NOT_FOUND")


def handle_durable_prefix_delete(h, remaining: str):
    """DELETE /api/durable/tasks/{id} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少任务 ID", "INVALID_PARAM")
        return
    task_id = parts[0]
    handle_durable_delete_task(h, task_id)


def handle_durable_update_task(h, task_id: str, body):
    """PUT /api/durable/tasks/{id} —— 更新任务元数据。

    参数：
    - name: 任务名称（可选）
    - description: 描述（可选）
    - metadata: 元数据（可选，合并更新）
    """
    try:
        from app.durable_execution import get_task_manager
        tm = get_task_manager()
        task = tm.get_task(task_id)
        if task is None:
            h._error(404, f"任务不存在: {task_id}", "NOT_FOUND")
            return

        update_fields = {}
        if "name" in body:
            update_fields["name"] = body["name"]
        if "description" in body:
            update_fields["description"] = body["description"]
        if "metadata" in body and isinstance(body["metadata"], dict):
            existing_meta = task.metadata or {}
            existing_meta.update(body["metadata"])
            update_fields["metadata"] = existing_meta

        if not update_fields:
            h._error(400, "没有提供要更新的字段", "INVALID_PARAM")
            return

        tm._update_task(task_id, **update_fields)
        updated = tm.get_task(task_id)
        h._success({
            "task": updated.to_dict() if updated else None,
            "updated_fields": list(update_fields.keys()),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "DURABLE_ERROR")


def handle_durable_prefix_update(h, remaining: str, body):
    """PUT /api/durable/tasks/{id} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少任务 ID", "INVALID_PARAM")
        return
    handle_durable_update_task(h, parts[0], body)
