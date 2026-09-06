"""A2A 协议 / 生态发现 域 HTTP 路由处理器（从 server.py 外置）。

handler 签名：``def handle_xxx(h)`` / ``def handle_xxx(h, body)``；``h`` 为 server.Handler 实例，
共享状态经 ``h.svc`` 访问（AGENT / WORKERS / A2ARegistry / build_agent_card / dispatch 等）。
"""
from urllib.parse import urlparse, parse_qs
import time


def handle_a2a_rpc(h, body):
    """POST /a2a —— A2A 1.0 JSON-RPC 端点（SendMessage / GetTask / CancelTask / SubscribeToTask）。"""
    if not h._check_a2a_bearer():
        # 契约①：JSON-RPC 层错误一律走 envelope（HTTP 200 + error.code），不裸返回 HTTP 401
        rpc_id = body.get("id", "1") if isinstance(body, dict) else None
        h._success({"jsonrpc": "2.0", "id": rpc_id,
                     "error": {"code": -32000,
                               "message": "未授权：缺少或错误的 A2A Token（需 Authorization: Bearer <SA_A2A_TOKEN>）"}})
        return
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    rpc_id = body.get("id", "1")
    method = body.get("method")
    params = body.get("params") or {}
    if not method:
        h._json(200, {"jsonrpc": "2.0", "id": rpc_id,
                     "error": {"code": -32600, "message": "缺少 method"}})
        return

    # —— 提取发件人（优先放 metadata，兼容顶层 sender/senderId）——
    _md = params.get("metadata") or {}
    sender = _md.get("sender") or params.get("sender") or "对端 Agent"
    sender_id = _md.get("senderId") or params.get("senderId") or sender

    def executor(message: str):
        """真实执行器：包一层 AGENT.run（同步跨线程到常驻事件循环）。

        返回结构化 dict ``{reply, thread_id, transcript}``：``transcript`` 为本端
        该次执行的完整会话消息（``AGENT.sessions[tid].messages``），供对端把远程
        Agent 的协作对话在 UI 内联展示。兼容测试用 echo 执行器返回纯字符串。
        """
        import uuid as _uuid
        import json as _json
        tid = "a2a-" + _uuid.uuid4().hex[:12]
        res = h.svc.run_async(h.svc.AGENT.run(tid, message, model=h.svc.AGENT.model), timeout=300)
        reply = res.get("reply") or res.get("error") or ""
        transcript = None
        try:
            sess = h.svc.AGENT.sessions.get(tid)
            if sess is not None:
                # JSON 安全拷贝：消息里可能有非严格可序列化值（default=str 兜底）
                transcript = _json.loads(_json.dumps(sess.messages, ensure_ascii=False, default=str))
        except Exception:  # noqa: BLE001 - 取转录失败不影响主回复
            transcript = None
        # 记录 A2A 入站（供前端「收件箱」展示别的智能体发来的消息）
        try:
            from app.a2a_inbox import add_inbound
            add_inbound(sender=sender, sender_id=sender_id, content=message, thread_id=tid)
        except Exception:  # noqa: BLE001 - 写入失败不影响主回复
            pass
        # 把 a2a- 会话落进 chat_history.json（与前端普通会话同一存储），
        # 否则 /api/sessions 不含它，前端「查看会话」hydrate 不到 → 点开空白。
        try:
            from app import chat_history
            chat_history.save_thread(
                tid,
                (message or "A2A 入站消息")[:40],
                int(time.time()),
                transcript if transcript is not None else [],
            )
        except Exception:  # noqa: BLE001 - 落盘失败不影响主回复
            pass
        return {"reply": reply, "thread_id": tid, "transcript": transcript}

    # message/send 且请求流式 → SSE 事件流（working / completed+artifact 帧）
    want_sse = ("text/event-stream" in h.headers.get("Accept", "")) or \
        bool(params.get("capabilities", {}).get("streaming"))
    if method == "SendMessage" and want_sse:
        h._sse_a2a(body, executor)
        return
    if method == "SubscribeToTask" and want_sse:
        h._sse_subscribe(body)
        return
    h._success(h.svc.dispatch(method, params, executor=executor, id_=rpc_id))
def handle_a2a_directory_get(h):
    """GET /api/a2a —— 生态伙伴目录列表（注册中心）+ 本机 A2A 实例自描述。

    自描述字段供前端「本机 A2A 实例」横幅展示，让本端知道如何被对端发现/调用。
    """
    try:
        import os
        from app.a2a_server import PROTOCOL_VERSION

        agents = h.svc.A2ARegistry().list()
        base = f"http://{h.svc.HOST}:{h.svc.PORT}"
        h._success({
            "agents": agents,
            "count": len(agents),
            "self_id": f"{h.svc.HOST}:{h.svc.PORT}",
            # —— 本机 A2A 实例自描述（前端横幅）——
            "enabled": True,
            "agent_card_url": f"{base}/.well-known/agent-card.json",
            "a2a_endpoint": f"{base}/a2a",
            "protocol_version": PROTOCOL_VERSION,
            "token_configured": bool(os.environ.get("SA_A2A_TOKEN")),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def handle_a2a_directory_post(h, body):
    """POST /api/a2a —— 拉取远程 AgentCard 并登记进注册中心。"""
    if not h._is_local():
        h._error(403, "伙伴目录为管理面，仅限本机访问", "FORBIDDEN")
        return
    card_url = str(body.get("card_url") or "").strip()
    if not card_url:
        h._error(400, "card_url 不能为空", "INVALID_PARAM")
        return
    if not card_url.lower().startswith("http"):
        h._error(400, "card_url 必须是 http(s) 地址，如 http://host:port/.well-known/agent-card.json", "INVALID_PARAM")
        return
    try:
        from urllib.parse import urlparse as _up
        from app.a2a_client import fetch_agent_card

        card = fetch_agent_card(card_url)
        # upsert：同一 card_url = 同一实例。先按 card_url 找已有条目并覆盖其 id，
        # 避免「self 注册 id（0.0.0.0:876X）vs 卡片 url netloc（127.0.0.1:876X）」分裂导致刷新变新增重复伙伴。
        registry = h.svc.A2ARegistry()
        existing = next((e for e in registry.list() if e.get("card_url") == card_url), None)
        if existing is not None:
            agent_id = existing["id"]
        else:
            # 新条目：以卡片自身的 url 主机作为注册 id（与 _resolve_target_url 查表一致）
            # 兼容 1.0 的 supportedInterfaces[].url 与遗留顶层 url 字段
            card_url_field = card.get("url")
            if not card_url_field and card.get("supportedInterfaces"):
                card_url_field = card["supportedInterfaces"][0].get("url")
            host = (card_url_field and _up(card_url_field).netloc) or _up(card_url).netloc
            agent_id = host or card_url
        name = card.get("name") or agent_id
        entry = registry.register(agent_id, card_url, card=card, name=name)
        h._success({"ok": True, "agent": entry, "agents": registry.list()})
    except Exception as exc:  # noqa: BLE001
        h._json(502, {"error": f"拉取 AgentCard 失败：{exc}"})


def handle_a2a_delete(h):
    """DELETE /api/a2a?id= —— 从生态伙伴目录移除一个 agent。"""
    qs = parse_qs(urlparse(h.path).query)
    aid = (qs.get("id") or [""])[0]
    if not aid:
        h._error(400, "缺少 id 参数", "INVALID_PARAM")
        return
    ok = h.svc.A2ARegistry().unregister(aid)
    h._success({"ok": ok, "agents": h.svc.A2ARegistry().list()})
def handle_agent_card(h):
    """GET /.well-known/agent-card.json —— A2A AgentCard（生态自动发现用，base 动态取 Host 头）。"""
    host_hdr = h.headers.get("Host") or f"{h.svc.HOST}:{h.svc.PORT}"
    base = f"http://{host_hdr}"
    err = h.svc.ensure_agent()
    card = h.svc.build_agent_card(h.svc.AGENT if not err else None, base)
    h._success(card)
def handle_a2a_method_not_allowed(h):
    """GET /a2a —— JSON-RPC 端点只接受 POST；GET 返回 405。"""
    h._error(405, "Method Not Allowed", "METHOD_NOT_ALLOWED", details={"hint": "POST JSON-RPC to /a2a"})


def handle_a2a_inbox_get(h):
    """GET /api/a2a/inbox —— 列出入站 A2A 消息（别的智能体发来的），含未读数。"""
    try:
        from app.a2a_inbox import list_inbound, unread_count

        items = list_inbound()
        h._success({"items": items, "unread": unread_count(), "count": len(items)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def handle_a2a_inbox_post(h, body, rest):
    """POST /api/a2a/inbox/<id>/read —— 标记一条入站消息为已读（管理面，仅本机）。"""
    if not h._is_local():
        h._error(403, "收件箱为管理面，仅限本机访问", "FORBIDDEN")
        return
    iid = rest.strip("/").split("/")[0]
    if not iid:
        h._error(400, "缺少 id", "INVALID_PARAM")
        return
    from app.a2a_inbox import mark_read

    h._success({"ok": mark_read(iid)})
def handle_a2a_inbox_delete(h, rest):
    """DELETE /api/a2a/inbox/<id> —— 删除一条入站消息（管理面，仅本机）。"""
    if not h._is_local():
        h._error(403, "收件箱为管理面，仅限本机访问", "FORBIDDEN")
        return
    iid = rest.strip("/")
    if not iid:
        h._error(400, "缺少 id", "INVALID_PARAM")
        return
    from app.a2a_inbox import delete_inbound

    h._success({"ok": delete_inbound(iid)})