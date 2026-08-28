"""对话 / 执行 / 轨迹 域 HTTP 路由处理器（从 server.py 外置）。

每个 handler 形如 ``def handle_xxx(h, body=None, name=None)``，其中 ``h`` 是
``server.Handler`` 实例（提供 self._json / self.path / self.headers 等），
共享的服务与全局状态经 ``h.svc``（server._Services）访问，避免 api 模块反向
import app.server 引发 ``python -m app.server`` 双初始化（双事件循环 / 双 AGENT）。
"""
from urllib.parse import urlparse, parse_qs

from app.models_config import configured_default_model


def handle_logs(h):
    """GET /api/logs —— 运行日志（内存环）增量拉取。"""
    q = parse_qs(urlparse(h.path).query)
    try:
        limit = min(max(1, int((q.get("limit") or ["300"])[0])), 500)
    except ValueError:
        limit = 300
    with h.svc._RING_LOCK:
        total = len(h.svc._LOG_RING)
        items = list(h.svc._LOG_RING)
    if "offset" in q:
        try:
            offset = max(0, int(q["offset"][0]))
        except ValueError:
            offset = max(0, total - limit)
    else:
        offset = max(0, total - limit)
    if offset > total:
        offset = 0
    entries = [
        {"ts": ts, "text": h.svc._mask_log(text), "level": level, "seq": seq}
        for ts, text, level, seq in items[offset:offset + limit]
    ]
    h._json(200, {"entries": entries, "total": total, "offset": offset, "limit": limit})


def handle_chat(h, body):
    """POST /api/chat —— 主对话端点（含 SSE 流式与引擎异常降级纯聊天）。"""
    messages = body.get("messages", [])
    thread_id = str(body.get("thread_id") or "default")
    # 模型来源只有两处：请求显式指定 > models.json 配置的 default_model。
    # 不设硬编码兜底——两者皆无则显式报错，不在后端偷偷替用户选模型。
    model = body.get("model") or configured_default_model()
    if not model:
        h._json(400, {
            "error": "未指定模型，且 models.json 未配置 default_model",
            "hint": "请在前端「模型配置」里设置默认模型，或在请求体中显式传 model",
        })
        return
    user_msg = next((h._flatten_msg(m) for m in reversed(messages)
                     if m.get("role") == "user"), "")

    if not user_msg:
        h._json(400, {"error": "缺少用户消息"})
        return

    # 流式请求：Accept: text/event-stream → SSE 事件流（token 增量实时下发）
    if "text/event-stream" in h.headers.get("Accept", ""):
        h._sse_chat(thread_id, user_msg, model)
        return

    err = h.svc.ensure_agent()
    if not err:
        result = None
        try:
            result = h.svc.run_async(h.svc.AGENT.run(thread_id, user_msg, model=model), timeout=300)
        except Exception as exc:  # noqa: BLE001 - 引擎异常降级纯聊天
            print(f"[agent] run 异常，降级纯聊天: {exc}")
        if result is not None:
            try:
                h._json(200, result)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                # 客户端断开（刷新/关页/测试管道截断）：引擎已正常完成，仅丢弃响应，不降级
                print(f"[agent] 客户端已断开，响应丢弃（引擎已正常完成）: {thread_id}")
            return

    # 降级：纯聊天（保留小E人设）；若路由器已注册该模型则走对应适配器（多模型感知）
    try:
        clean = []
        for m in messages:
            c = h._flatten_msg(m)
            if c:
                clean.append({"role": m.get("role", "user"), "content": c})
        clean = [{"role": "system", "content": h.svc.build_fallback_prompt(model)}] + clean
        if h.svc.AGENT.router and model in h.svc.AGENT.router.available_models():
            res = h.svc.run_async(h.svc.AGENT.router.chat(clean, model=model))
            reply = res.content
        else:
            reply = h.svc.call_deepseek(clean, model)
        h._json(200, {"reply": reply, "tools_used": [], "degraded": True})
    except Exception as exc:  # noqa: BLE001
        h._json(502, {"error": str(exc)})


def handle_resume(h, body):
    """POST /api/resume —— 审批回执（human-in-the-loop）。"""
    thread_id = str(body.get("thread_id") or "default")
    decision = body.get("decision") or "approve"
    note = body.get("note")
    if h.svc.ensure_agent():
        h._json(503, {"error": "agent 未就绪"})
        return
    try:
        result = h.svc.run_async(h.svc.AGENT.resume(thread_id, decision=decision, note=note), timeout=300)
        h._json(200, result)
    except Exception as exc:  # noqa: BLE001
        h._json(502, {"error": f"{type(exc).__name__}: {exc}"})


def handle_stop(h, body):
    """POST /api/stop —— 一键终止指定 thread 的执行。"""
    thread_id = str(body.get("thread_id") or "default")
    fut = h.svc._RUNNING.get(thread_id)
    if fut and not fut.done():
        fut.cancel()
        h._json(200, {"ok": True, "stopped": True, "thread_id": thread_id})
    else:
        h._json(200, {"ok": True, "stopped": False, "thread_id": thread_id})


def handle_groups(h, body):
    """POST /api/groups —— 设置工具组白名单（即时生效 + 落盘重启保持）。"""
    if h.svc.ensure_agent():
        h._json(503, {"error": "agent 未就绪"})
        return
    groups = body.get("groups")
    if groups is not None and not isinstance(groups, list):
        h._json(400, {"error": "groups 必须是数组"})
        return
    if groups is not None and not all(isinstance(g, str) and g.strip() for g in groups):
        h._json(400, {"error": "groups 元素必须是非空字符串"})
        return
    active = h.svc.AGENT.set_active_groups(groups)
    # 落盘（runtime_settings.json）：重启后保持用户选择，不再悄悄回退默认组。
    # null = 用户显式选择全量注入（tool_groups_given 区分「未传」与「传 null」）。
    from app.settings_store import save_runtime_settings
    saved = save_runtime_settings(active_tool_groups=groups, tool_groups_given=True)
    print(f"[groups] 白名单已更新并持久化: {active or 'all'}", flush=True)
    h._json(200, {"active_groups": active or "all", "persisted": saved["active_tool_groups"]})


def handle_trace(h):
    """GET /api/trace —— 节点级轨迹事件。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    h._json(200, {"events": h.svc.AGENT.tracer.events()})


def handle_synapse_stats(h):
    """GET /api/synapse-stats —— 突触权重历史边统计（图路由学习）。"""
    try:
        from app import synapses
        h._json(200, {"edges": synapses.stats(limit=200)})
    except Exception as exc:  # noqa: BLE001
        h._json(500, {"error": str(exc)})


def handle_tools(h):
    """GET /api/tools —— 已注册工具清单。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    h._json(200, {
        "tools": h.svc.AGENT.tool_specs(),
        "total": len(h.svc.AGENT.tool_specs()),
        "active_groups": sorted(h.svc.AGENT.active_groups) if h.svc.AGENT.active_groups else "all",
    })
