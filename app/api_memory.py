# -*- coding: utf-8 -*-
"""记忆 / 长程任务 / 反馈 域 HTTP 路由（原生 FastAPI）。"""
import asyncio
import logging
import time

from fastapi import Depends, Request

from app.http_utils import body_json, fail, get_auth_ctx, ok
from app.memory_store import TRUSTED_SOURCES

logger = logging.getLogger("synapse_agent.api_memory")


async def handle_tasks(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/tasks —— 长程任务列表。"""
    from app import tasks as tasks_lib
    tid = request.query_params.get("thread_id", "")
    st = request.query_params.get("status", "")
    items = tasks_lib.list_tasks(thread_id=tid, status=st)
    return ok({"tasks": items, "count": len(items)})


async def handle_tasks_delete(request: Request, ctx=Depends(get_auth_ctx)):
    """DELETE /api/tasks?id= —— 删除长程任务。"""
    from app import tasks as tasks_lib
    tid = request.query_params.get("id", "")
    if not tid:
        return fail(400, "缺少 id 参数", "INVALID_PARAM")
    deleted = tasks_lib.delete_task(tid)
    return ok({"ok": deleted, "tasks": tasks_lib.list_tasks()})


async def handle_memories_get(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/memories —— 长期记忆列表。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    mem = ctx.agent._memory
    mems = mem.all()
    for m in mems:
        m["created"] = time.strftime("%m-%d %H:%M",
                                     time.localtime(m["last_used"]))
    return ok({"memories": mems, "count": len(mems),
               "link_count": mem.link_count()})


async def handle_memories_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/memories —— 记忆反馈 / 清空。"""
    body = await body_json(request)
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    mem = ctx.agent._memory
    action = body.get("action")
    if action == "clear":
        mem.clear()
        return ok({"count": 0})
    if action == "feedback":
        try:
            mem_id = int(body.get("id", -1))
            delta = float(body.get("delta", 0))
        except (TypeError, ValueError):
            return fail(400, "id/delta 必须是数字", "INVALID_PARAM")
        return ok({"id": mem_id, "score": mem.feedback(mem_id, delta)})
    return fail(400, "未知操作（action: feedback|clear）", "INVALID_PARAM")


async def handle_memory_brief(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/memory/brief —— 记忆摘要文档。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    mem = ctx.agent._memory
    ts = mem.doc_updated_at("brief")
    return ok({
        "content": mem.get_doc("brief") or "",
        "updated_at": time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "",
    })


async def handle_memory_brief_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/memory/brief —— 保存用户编辑的摘要文档。"""
    body = await body_json(request)
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    content = str(body.get("content") or "").strip()
    if not content:
        return fail(400, "内容不能为空", "INVALID_PARAM")
    ctx.agent._memory.set_doc(content[:2000])
    return ok()


async def handle_memory_brief_regen(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/memory/brief/regen —— LLM 后台蒸馏重建摘要。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})

    async def _regen():
        try:
            await ctx.agent._regen_brief_doc()
        except Exception as exc:  # noqa: BLE001
            logger.warning("记忆摘要蒸馏后台任务失败：%s", exc)

    asyncio.create_task(_regen())
    return ok(hint="蒸馏已在后台执行，几秒后重新打开面板查看")


async def handle_memory_scenes(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/memory/scenes —— 会话流水时间线。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    rows = ctx.agent._memory.list_scenes(limit=50)
    out = [{
        "id": r["id"],
        "thread_id": r["thread_id"],
        "digest": r["digest"],
        "when": time.strftime("%m-%d %H:%M", time.localtime(r["created_at"])),
    } for r in rows]
    return ok({"scenes": out, "total": len(out)})


async def handle_memories_delete(request: Request, ctx=Depends(get_auth_ctx)):
    """DELETE /api/memories?id= —— 物理淘汰单条记忆。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    try:
        mem_id = int(request.query_params.get("id", "-1"))
    except ValueError:
        return fail(400, "id 必须是数字", "INVALID_PARAM")
    removed = ctx.agent._memory.hard_delete(mem_id)
    return ok({"removed": removed, "id": mem_id})


async def handle_search(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/search?q=&k= —— 同时搜经验记忆与原文存档。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    q = request.query_params.get("q", "").strip()
    try:
        k = int(request.query_params.get("k", "5"))
    except ValueError:
        k = 5
    k = max(1, min(k, 20))
    agent = ctx.agent
    memories = agent._memory.search(q, k=k, sources=TRUSTED_SOURCES) if q else []
    transcripts = agent._transcripts.search_transcripts(q, k=k) if q else []
    for m in memories:
        m["created"] = time.strftime("%m-%d %H:%M",
                                     time.localtime(m.get("last_used", 0)))
    return ok({
        "query": q,
        "memories": memories,
        "transcripts": transcripts,
        "total": {"memories": len(memories), "transcripts": len(transcripts)},
    })


async def handle_memory_retract(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/memory/retract —— 撤回一条记忆。body: {id, superseded_by?}。"""
    body = await body_json(request)
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    try:
        mem_id = int(body.get("id", -1))
    except (TypeError, ValueError):
        return fail(400, "id 必须是数字", "INVALID_PARAM")
    ok_ = ctx.agent._memory.retract(mem_id,
                                    superseded_by=body.get("superseded_by"))
    return ok({"id": mem_id, "status": "retracted"} if ok_ else None)


async def handle_memory_reinstate(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/memory/reinstate —— 恢复被撤回记忆。"""
    body = await body_json(request)
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    try:
        mem_id = int(body.get("id", -1))
    except (TypeError, ValueError):
        return fail(400, "id 必须是数字", "INVALID_PARAM")
    ok_ = ctx.agent._memory.reinstate(mem_id)
    return ok({"id": mem_id, "status": "active"} if ok_ else None)


async def handle_memory_link(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/memory/link —— 建关联。"""
    body = await body_json(request)
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    try:
        from_id = int(body.get("from_id", -1))
        to_id = int(body.get("to_id", -1))
    except (TypeError, ValueError):
        return fail(400, "from_id/to_id 必须是数字", "INVALID_PARAM")
    if from_id < 0 or to_id < 0:
        return fail(400, "缺少 from_id/to_id", "INVALID_PARAM")
    ok_ = ctx.agent._memory.link(
        from_id, to_id,
        relation=str(body.get("relation", "related")),
        weight=float(body.get("weight", 1.0)))
    return ok({"from_id": from_id, "to_id": to_id} if ok_ else None)


async def handle_memory_links_get(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/memory/links?mem_id= —— 查关联边 + 邻接记忆。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    try:
        mem_id = int(request.query_params.get("mem_id", "-1"))
    except ValueError:
        return fail(400, "mem_id 必须是数字", "INVALID_PARAM")
    mem = ctx.agent._memory
    return ok({"mem_id": mem_id,
               "links": mem.links_for(mem_id),
               "related": mem.related(mem_id, k=10, include_retracted=True)})


async def handle_memory_rebuild_links(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/memory/rebuild-links —— 全量重建共现关联图。"""
    body = await body_json(request)
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    try:
        threshold = float(body["threshold"]) if "threshold" in body else None
        max_per_node = int(body["max_per_node"]) if "max_per_node" in body else None
    except (TypeError, ValueError):
        return fail(400, "threshold/max_per_node 类型错误", "INVALID_PARAM")
    res = ctx.agent._memory.rebuild_links(
        threshold=threshold, max_per_node=max_per_node, force=True)
    return ok(res)


async def handle_synthesize_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/memory/synthesize —— 手动触发画像合成（调试 / 兜底）。"""
    body = await body_json(request)
    if ctx.ensure_agent():
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
    force = bool(body.get("force", False))
    agent = ctx.agent
    loop = asyncio.get_event_loop()

    async def _achat(prompt: str) -> str:
        r = await agent.router.chat(
            [{"role": "user", "content": prompt}], model=agent.model)
        return (r.content or "") if r else ""

    def _llm(prompt: str) -> str:
        try:
            return asyncio.run_coroutine_threadsafe(
                _achat(prompt), loop).result(timeout=120)
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[profile] 合成 LLM 失败: {type(exc).__name__}: {exc}")
            return ""

    def _work():
        return agent._memory.synthesize_profile(_llm, force=force)

    try:
        result = await asyncio.to_thread(_work)
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"合成异常: {type(exc).__name__}: {exc}",
                    "INTERNAL_ERROR")
    return ok(result)


async def handle_feedback_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/feedback —— 消息点赞/点踩。"""
    from app import feedback
    body = await body_json(request)
    tid, idx, verdict = (body.get("thread_id"), body.get("msg_index"),
                         body.get("verdict"))
    if tid is None or idx is None or verdict not in ("up", "down"):
        return fail(400, "需要 thread_id / msg_index / verdict(up|down)",
                    "INVALID_PARAM")
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        return fail(400, "msg_index 必须是整数", "INVALID_PARAM")
    entry = feedback.record(str(tid), idx, verdict,
                            content=body.get("content") or "",
                            model=body.get("model") or "")
    return ok({"entry": entry, "counts": feedback.counts(),
               "learning": {"verdict": verdict, "attributed": False,
                            "edges": []}})


async def handle_feedback_get(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/feedback —— 反馈统计。"""
    from app import feedback
    try:
        limit = min(max(1, int(request.query_params.get("limit", "50"))), 200)
    except ValueError:
        limit = 50
    return ok({"counts": feedback.counts(), "recent": feedback.recent(limit)})
