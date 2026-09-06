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
    h._json(200, {
        "ok": True,
        "engine": engine,
        "has_default_model": has_model,
        "port": getattr(h.svc, "PORT", None),
        "ts": time.time(),
    })


def handle_tasks(h):
    """GET /api/tasks —— 长程任务列表（multi-day 编排）。"""
    from app import tasks as tasks_lib
    q = parse_qs(urlparse(h.path).query)
    tid = (q.get("thread_id") or [""])[0]
    st = (q.get("status") or [""])[0]
    h._json(200, {"tasks": tasks_lib.list_tasks(thread_id=tid, status=st),
                 "count": len(tasks_lib.list_tasks(thread_id=tid, status=st))})


def handle_tasks_delete(h):
    """DELETE /api/tasks?id= —— 删除长程任务。"""
    qs = parse_qs(urlparse(h.path).query)
    tid = (qs.get("id") or [""])[0]
    if not tid:
        h._json(400, {"error": "缺少 id 参数"})
        return
    from app import tasks as tasks_lib
    ok = tasks_lib.delete_task(tid)
    h._json(200, {"ok": ok, "tasks": tasks_lib.list_tasks()})


def handle_memories_get(h):
    """GET /api/memories —— 长期记忆列表（记忆即决策）。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    mems = h.svc.AGENT._memory.all()
    for m in mems:
        m["created"] = time.strftime("%m-%d %H:%M", time.localtime(m["last_used"]))
    h._json(200, {"memories": mems, "count": len(mems),
                  "link_count": h.svc.AGENT._memory.link_count()})


def handle_memories_post(h, body):
    """POST /api/memories —— 记忆反馈 / 清空。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    action = body.get("action")
    if action == "clear":
        h.svc.AGENT._memory.clear()
        h._json(200, {"ok": True, "count": 0})
        return
    if action == "feedback":
        try:
            mem_id = int(body.get("id", -1))
            delta = float(body.get("delta", 0))
        except (TypeError, ValueError):
            h._json(400, {"error": "id/delta 必须是数字"})
            return
        new_score = h.svc.AGENT._memory.feedback(mem_id, delta)
        h._json(200, {"ok": True, "id": mem_id, "score": new_score})
        return
    h._json(400, {"error": "未知操作（action: feedback|clear）"})


def handle_memory_brief(h):
    """GET /api/memory/brief —— 记忆摘要文档（MEMORY.md 层）+ 元信息。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    mem = h.svc.AGENT._memory
    content = mem.get_doc("brief") or ""
    ts = mem.doc_updated_at("brief")
    h._json(200, {
        "content": content,
        "updated_at": time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "",
    })


def handle_memory_brief_post(h, body):
    """POST /api/memory/brief —— 保存用户编辑的摘要文档。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    content = str((body or {}).get("content") or "").strip()
    if not content:
        h._json(400, {"error": "内容不能为空"})
        return
    h.svc.AGENT._memory.set_doc(content[:2000])
    h._json(200, {"ok": True})


def handle_memory_brief_regen(h, body=None):
    """POST /api/memory/brief/regen —— LLM 从 user 记忆蒸馏重建摘要（后台执行）。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    import asyncio as _aio
    from app.server import _LOOP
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
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    rows = h.svc.AGENT._memory.list_scenes(limit=50)
    import time as _t
    out = [{
        "id": r["id"],
        "thread_id": r["thread_id"],
        "digest": r["digest"],
        "when": _t.strftime("%m-%d %H:%M", _t.localtime(r["created_at"])),
    } for r in rows]
    h._json(200, {"scenes": out, "total": len(out)})


def handle_memories_delete(h):
    """DELETE /api/memories?id= —— 强制淘汰单条记忆。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    qs = parse_qs(urlparse(h.path).query)
    try:
        mem_id = int((qs.get("id") or ["-1"])[0])
    except ValueError:
        h._json(400, {"error": "id 必须是数字"})
        return
    # 2026-09-04：用户点"删除" = 物理删除（feedback(-1000) 只是软撤回，
    # 列表还显示"已撤回"——用户感知为"删不掉"）
    removed = h.svc.AGENT._memory.hard_delete(mem_id)
    h._json(200, {"ok": True, "removed": removed, "id": mem_id})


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
        h._json(503, {"error": "agent 未就绪", "detail": err})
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
    h._json(200, {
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
        h._json(503, {"error": "agent 未就绪", "detail": err}); return
    try:
        mem_id = int(body.get("id", -1))
    except (TypeError, ValueError):
        h._json(400, {"error": "id 必须是数字"}); return
    ok = h.svc.AGENT._memory.retract(mem_id, superseded_by=body.get("superseded_by"))
    h._json(200, {"ok": ok, "id": mem_id, "status": "retracted"})


def handle_memory_reinstate(h, body):
    """POST /api/memory/reinstate —— 恢复一条被撤回的记忆（纠错被推翻）。body: {id}。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err}); return
    try:
        mem_id = int(body.get("id", -1))
    except (TypeError, ValueError):
        h._json(400, {"error": "id 必须是数字"}); return
    ok = h.svc.AGENT._memory.reinstate(mem_id)
    h._json(200, {"ok": ok, "id": mem_id, "status": "active"})


def handle_memory_link(h, body):
    """POST /api/memory/link —— 建关联。body: {from_id, to_id, relation?, weight?}。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err}); return
    try:
        from_id = int(body.get("from_id", -1)); to_id = int(body.get("to_id", -1))
    except (TypeError, ValueError):
        h._json(400, {"error": "from_id/to_id 必须是数字"}); return
    if from_id < 0 or to_id < 0:
        h._json(400, {"error": "缺少 from_id/to_id"}); return
    ok = h.svc.AGENT._memory.link(from_id, to_id,
                                  relation=str(body.get("relation", "related")),
                                  weight=float(body.get("weight", 1.0)))
    h._json(200, {"ok": ok, "from_id": from_id, "to_id": to_id})


def handle_memory_links_get(h):
    """GET /api/memory/links?mem_id= —— 查某记忆的关联边 + 邻接记忆（含被撤回，显式纠错脉络）。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err}); return
    from urllib.parse import urlparse, parse_qs
    qs = parse_qs(urlparse(h.path).query)
    try:
        mem_id = int((qs.get("mem_id") or ["-1"])[0])
    except ValueError:
        h._json(400, {"error": "mem_id 必须是数字"}); return
    mem = h.svc.AGENT._memory
    h._json(200, {"mem_id": mem_id, "links": mem.links_for(mem_id),
                  "related": mem.related(mem_id, k=10, include_retracted=True)})


def handle_memory_rebuild_links(h, body=None):
    """POST /api/memory/rebuild-links —— 手动全量重建共现关联图（M3 自动建链触发）。

    body 可选：{threshold?: float, max_per_node?: int}。返回 {checked, links}（links=-1 表示被节流跳过）。
    """
    body = body or {}
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err}); return
    try:
        threshold = float(body["threshold"]) if "threshold" in body else None
        max_per_node = int(body["max_per_node"]) if "max_per_node" in body else None
    except (TypeError, ValueError):
        h._json(400, {"error": "threshold/max_per_node 类型错误"}); return
    res = h.svc.AGENT._memory.rebuild_links(threshold=threshold, max_per_node=max_per_node, force=True)
    h._json(200, {"ok": True, **res})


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


def handle_profile_get(h):
    """GET /api/profile —— 用户画像 facets（前端「画像」tab）。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    rows = h.svc.AGENT._memory._profile_rows()
    facets = [
        {
            "facet": f,
            "label": _PROFILE_LABELS.get(f, f),
            "value": d["value"],
            "confidence": round(d["confidence"], 2),
            "source": d["source"],
        }
        for f, d in rows.items()
    ]
    # 补齐未填充 facet（前端始终展示 5 格，便于手动补全）
    have = {f["facet"] for f in facets}
    for f in _PROFILE_FACETS:
        if f not in have:
            facets.append({"facet": f, "label": _PROFILE_LABELS.get(f, f),
                            "value": "", "confidence": 0.0, "source": "agent"})
    h._json(200, {"facets": facets, "count": len(facets)})


def handle_profile_post(h, body):
    """POST /api/profile —— 手动编辑 / 覆盖某 facet（source='user'，不被蒸馏覆盖）。

    body: {"action": "upsert", "facet": "taboo", "value": "...", "confidence": 1.0}
    """
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    if body.get("action") != "upsert":
        h._json(400, {"error": "未知操作（action: upsert）"})
        return
    facet = (body.get("facet") or "").strip()
    value = (body.get("value") or "").strip()
    if facet not in _PROFILE_FACETS:
        h._json(400, {"error": f"facet 必须是 {', '.join(_PROFILE_FACETS)}"})
        return
    if not value:
        h._json(400, {"error": "value 不能为空"})
        return
    try:
        conf = float(body.get("confidence", 1.0))
    except (TypeError, ValueError):
        conf = 1.0
    h.svc.AGENT._memory.upsert_profile(facet, value, confidence=conf, source="user")
    h._json(200, {"ok": True, "facet": facet, "source": "user"})


def handle_synthesize_post(h, body):
    """POST /api/memory/synthesize —— 手动触发画像合成（调试 / 兜底）。

    用 agent.router.chat 作 llm_fn（廉价模型即可，此处复用主模型，由路由选择）。
    合成失败不影响主流程——返回错误明细，前端提示。
    """
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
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
            print(f"[profile] 合成 LLM 失败: {type(exc).__name__}: {exc}")
            return ""

    try:
        result = agent._memory.synthesize_profile(_llm, force=force)
    except Exception as exc:  # noqa: BLE001
        h._json(500, {"error": f"合成异常: {type(exc).__name__}: {exc}"})
        return
    h._json(200, result)


def handle_feedback_post(h, body):
    """POST /api/feedback —— 消息点赞/点踩：落库（learning 字段为响应兼容占位）。

    body: {thread_id, msg_index, verdict("up"|"down"), content?, model?}
    """
    from app import feedback

    tid = body.get("thread_id")
    idx = body.get("msg_index")
    verdict = body.get("verdict")
    if tid is None or idx is None or verdict not in ("up", "down"):
        h._json(400, {"error": "需要 thread_id / msg_index / verdict(up|down)"})
        return
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        h._json(400, {"error": "msg_index 必须是整数"})
        return

    entry = feedback.record(str(tid), idx, verdict,
                            content=body.get("content") or "", model=body.get("model") or "")

    learning: dict = {"verdict": verdict, "attributed": False, "edges": []}
    h._json(200, {"ok": True, "entry": entry, "counts": feedback.counts(), "learning": learning})


def handle_feedback_get(h):
    """GET /api/feedback —— 反馈统计（up/down 计数 + 最近条目）。"""
    from app import feedback
    q = parse_qs(urlparse(h.path).query)
    try:
        limit = min(max(1, int((q.get("limit") or ["50"])[0])), 200)
    except ValueError:
        limit = 50
    h._json(200, {"counts": feedback.counts(), "recent": feedback.recent(limit)})
