"""对话 / 执行 / 轨迹 域 HTTP 路由处理器（从 server.py 外置）。

每个 handler 形如 ``def handle_xxx(h, body=None, name=None)``，其中 ``h`` 是
``server.Handler`` 实例（提供 self._json / self.path / self.headers 等），
共享的服务与全局状态经 ``h.svc``（server._Services）访问，避免 api 模块反向
import app.server 引发 ``python -m app.server`` 双初始化（双事件循环 / 双 AGENT）。
"""
from urllib.parse import urlparse, parse_qs

import json
import os
import time
from pathlib import Path

from app.models_config import configured_default_model
from app.graph_export import export_graph
from app.errors import (
    ErrorContext, make_error_response, log_error,
    classify_error, is_retryable,

)

import logging
logger = logging.getLogger(__name__)

# 引擎 run 的 API 层等待上限（秒）。仅为兜底安全网——真正的执行预算在引擎侧
# （max_steps / token 熔断 / 回合收集预算）。此前硬编码 300s 会腰斩合法的长编排
# （实测：comfyui img2img 全流程 5m23s，300s 处被杀 → 引擎异常被吞 → 静默降级
# 纯聊天，模型看不到任何工具上下文，产出"要不要我帮你跑"式作文）。
_API_RUN_TIMEOUT = float(os.environ.get("SA_API_TIMEOUT", "900"))


def _handle_api_error(h, exc, endpoint="unknown", thread_id=None):
    """统一 API 错误处理：记录日志 + 返回统一错误响应格式。

    Args:
        h: server.Handler 实例
        exc: 异常对象
        endpoint: 端点名称（用于日志）
        thread_id: 会话 ID（用于上下文）
    """
    ctx = ErrorContext(
        thread_id=thread_id,
        node_name=endpoint,
    )
    log_error(exc, ctx)
    response = make_error_response(exc, ctx)
    status_code = 500 if response["retryable"] else 400
    h._json(status_code, response)


def handle_golden_draft(h, body):
    """POST /api/golden/draft —— 把一条运行日志（真实失败/慢事件）起草为评测用例。

    body: {thread_id, text, fields?, expectation?}
    落盘到 eval/golden_drafts.json（**不并入正式评测集**，需人工确认后迁移）。
    查询原文优先取该线程首条 user 消息，便于复现。
    """
    body = body or {}
    thread_id = str(body.get("thread_id") or "").strip()
    text = str(body.get("text") or "").strip()
    if not text:
        h._error(400, "text 不能为空", "INVALID_PARAM")
        return
    fields = body.get("fields") or {}

    # 查询原文：该线程首条 user 消息（复现用；取不到就用日志文本兜底）
    query = ""
    if thread_id:
        # 兼容线程 id 的 t 前缀差异（前端存 "txxx"，日志环里是 "xxx"）
        for tid in (thread_id, "t" + thread_id):
            try:
                st = h.svc.AGENT.sessions.get(tid)
                msgs = (st.messages if st else None) or []
                query = next((m.get("content", "") for m in msgs
                              if m.get("role") == "user"), "")[:400]
                if query:
                    break
            except Exception:  # noqa: BLE001 - 取查询失败不阻塞起草
                continue

    draft = {
        "id": f"log_{int(time.time())}",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "run-log",
        "thread_id": thread_id,
        "trigger": {"tag": fields.get("tag"), "cat": fields.get("cat"),
                    "step": fields.get("step"), "dur_ms": fields.get("dur_ms"),
                    "tool": fields.get("tool"), "ok": fields.get("ok")},
        "log_text": text[:600],
        "query": query or text[:200],
        "max_steps": int(body.get("max_steps") or 30),
        "expectation": str(body.get("expectation") or ""),
        "status": "draft",
    }

    _DRAFTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = {"cases": []}
    if _DRAFTS_PATH.exists():
        try:
            data = json.loads(_DRAFTS_PATH.read_text(encoding="utf-8")) or {"cases": []}
        except Exception:  # noqa: BLE001 - 草稿文件损坏则重建
            data = {"cases": []}
    data.setdefault("cases", []).append(draft)
    _DRAFTS_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    logger.info(f"[golden] 起草用例 {draft['id']}（{fields.get('tag') or 'log'}）")
    h._success({"ok": True, "draft": draft, "total_drafts": len(data["cases"])})
def handle_golden_draft_action(h, body):
    """POST /api/golden/draft-action —— {id, action: "promote"|"delete"}。

    promote：草稿迁入 eval/golden_set.json 正式评测集（id 冲突自动加后缀），
    同时从草稿列表移除；delete：直接丢弃草稿。
    """
    body = body or {}
    did = str(body.get("id") or "")
    action = str(body.get("action") or "")
    if not did or action not in ("promote", "delete"):
        h._error(400, "需要 id 与 action（promote/delete）", "INVALID_PARAM")
        return

    _DRAFTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    drafts = {"cases": []}
    if _DRAFTS_PATH.exists():
        try:
            drafts = json.loads(_DRAFTS_PATH.read_text(encoding="utf-8")) or {"cases": []}
        except Exception:  # noqa: BLE001
            drafts = {"cases": []}
    cases = drafts.get("cases") or []
    idx = next((i for i, c in enumerate(cases) if c.get("id") == did), -1)
    if idx < 0:
        h._error(404, f"草稿 {did} 不存在", "NOT_FOUND")
        return
    draft = cases.pop(idx)

    promoted = None
    if action == "promote":
        gs_path = _DRAFTS_PATH.parent / "golden_set.json"
        gs = {"version": 1, "note": "", "cases": []}
        if gs_path.exists():
            try:
                gs = json.loads(gs_path.read_text(encoding="utf-8")) or gs
            except Exception:  # noqa: BLE001
                gs = {"version": 1, "note": "", "cases": []}
        existing_ids = {c.get("id") for c in gs.get("cases", [])}
        new_id = draft["id"]
        n = 1
        while new_id in existing_ids:
            n += 1
            new_id = f"{draft['id']}_{n}"
        trig = draft.get("trigger") or {}
        promoted = {
            "id": new_id,
            "query": draft.get("query") or draft.get("log_text", "")[:200],
            "max_steps": int(draft.get("max_steps") or 30),
            "source": "run-log",
            "trigger": trig,
            "expectation": draft.get("expectation") or "",
            "origin_log": draft.get("log_text", "")[:300],
        }
        gs.setdefault("cases", []).append(promoted)
        gs_path.write_text(json.dumps(gs, ensure_ascii=False, indent=1), encoding="utf-8")

    drafts["cases"] = cases
    _DRAFTS_PATH.write_text(
        json.dumps(drafts, ensure_ascii=False, indent=1), encoding="utf-8")
    logger.info(f"[golden] 草稿 {did} -> {action}")
    h._success({"ok": True, "action": action, "promoted": promoted,
                  "total_drafts": len(cases)})

def handle_chat(h, body):
    """POST /api/chat —— 主对话端点（含 SSE 流式与引擎异常降级纯聊天）。

    2026-09-07：添加请求幂等性控制。同一 thread 的同一消息重复发送时，
    直接复用已有结果（正在进行则等待，已完成则直接返回），不重复执行。
    """
    messages = body.get("messages", [])
    thread_id = str(body.get("thread_id") or "default")
    # 模型来源只有两处：请求显式指定 > models.json 配置的 default_model。
    # 不设硬编码兜底——两者皆无则显式报错，不在后端偷偷替用户选模型。
    model = body.get("model") or configured_default_model()
    if not model:
        h._error(400, "未指定模型，且 models.json 未配置 default_model", "INVALID_PARAM", details={"hint": "请在前端「模型配置」里设置默认模型，或在请求体中显式传 model"})
        return
    user_msg = next((h._flatten_msg(m) for m in reversed(messages)
                     if m.get("role") == "user"), "")

    if not user_msg:
        h._error(400, "缺少用户消息", "INVALID_PARAM")
        return

    # 请求幂等性：生成 request_id，检查缓存
    request_id = h.svc.get_request_id(body)
    cached = h.svc.get_cached_request(thread_id, request_id)

    # 流式请求：Accept: text/event-stream → SSE 事件流（token 增量实时下发）
    if "text/event-stream" in h.headers.get("Accept", ""):
        # 如果有已完成的缓存结果，直接作为 SSE 流发送（不重复执行）
        if cached and "result" in cached:
            h._sse_cached_result(cached["result"])
            return
        # 如果有正在进行的请求，等待它完成后再发送结果
        if cached and "future" in cached:
            try:
                result = cached["future"].result(timeout=_API_RUN_TIMEOUT)
                h._sse_cached_result(result or {})
            except Exception as exc:
                h._sse_chat(thread_id, user_msg, model)  # 等待失败，降级为正常执行
            return
        # 无缓存：正常执行，_sse_chat 内部会缓存结果
        h._sse_chat(thread_id, user_msg, model, request_id=request_id)
        return

    # 非流式请求：检查缓存
    if cached and "result" in cached:
        # 已完成：直接返回缓存结果
        h._success(cached["result"])
        return
    if cached and "future" in cached:
        # 正在进行：等待已有请求完成，不重复执行
        try:
            result = cached["future"].result(timeout=_API_RUN_TIMEOUT)
            h._success(result or {})
        except Exception as exc:
            # 等待失败，降级为正常执行
            pass
        else:
            return

    err = h.svc.ensure_agent()
    if not err:
        result = None
        # 幂等性：先缓存 future，让重复请求能等待
        import concurrent.futures
        fut = concurrent.futures.Future()
        h.svc.cache_request(thread_id, request_id, {"future": fut})
        try:
            result = h.svc.run_async(h.svc.AGENT.run(thread_id, user_msg, model=model), timeout=_API_RUN_TIMEOUT)
            fut.set_result(result)
            # 缓存最终结果
            h.svc.cache_request(thread_id, request_id, {"result": result})
        except Exception as exc:  # noqa: BLE001 - 引擎异常降级纯聊天
            logger.info(f"[agent] run 异常，降级纯聊天: {exc}")
            fut.set_exception(exc)
        if result is not None:
            # 会话回放：记录对话轮次
            try:
                if h.svc.replay_manager:
                    from app.integration import record_chat_request
                    reply = result.get("reply", "") if isinstance(result, dict) else ""
                    record_chat_request(h.svc.replay_manager, thread_id, user_msg, assistant_output=reply)
            except Exception:
                pass
            try:
                h._success(result)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                # 客户端断开（刷新/关页/测试管道截断）：引擎已正常完成，仅丢弃响应，不降级
                logger.info(f"[agent] 客户端已断开，响应丢弃（引擎已正常完成）: {thread_id}")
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
        h._success({"reply": reply, "tools_used": [], "degraded": True})
    except Exception as exc:  # noqa: BLE001
        h._error(502, str(exc), "BAD_GATEWAY")


def handle_resume(h, body):
    """POST /api/resume —— 审批回执（human-in-the-loop）。"""
    thread_id = str(body.get("thread_id") or "default")
    decision = body.get("decision") or "approve"
    note = body.get("note")
    if h.svc.ensure_agent():
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
        return
    try:
        result = h.svc.run_async(h.svc.AGENT.resume(thread_id, decision=decision, note=note), timeout=_API_RUN_TIMEOUT)
        h._success(result)
    except Exception as exc:  # noqa: BLE001
        h._error(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_stop(h, body):
    """POST /api/stop —— 一键终止指定 thread 的执行。"""
    thread_id = str(body.get("thread_id") or "default")
    fut = h.svc._RUNNING.get(thread_id)
    if fut and not fut.done():
        fut.cancel()
        h._success({"ok": True, "stopped": True, "thread_id": thread_id})
    else:
        h._success({"ok": True, "stopped": False, "thread_id": thread_id})
def handle_groups(h, body):
    """POST /api/groups —— 设置工具组白名单（即时生效 + 落盘重启保持）。"""
    if h.svc.ensure_agent():
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE")
        return
    groups = body.get("groups")
    if groups is not None and not isinstance(groups, list):
        h._error(400, "groups 必须是数组", "INVALID_PARAM")
        return
    if groups is not None and not all(isinstance(g, str) and g.strip() for g in groups):
        h._error(400, "groups 元素必须是非空字符串", "INVALID_PARAM")
        return
    active = h.svc.AGENT.set_active_groups(groups)
    # 落盘（runtime_settings.json）：重启后保持用户选择，不再悄悄回退默认组。
    # null = 用户显式选择全量注入（tool_groups_given 区分「未传」与「传 null」）。
    from app.settings_store import save_runtime_settings
    saved = save_runtime_settings(active_tool_groups=groups, tool_groups_given=True)
    logger.info(f"[groups] 白名单已更新并持久化: {active or 'all'}")
    h._success({"active_groups": active or "all", "persisted": saved["active_tool_groups"]})
def handle_trace(h):
    """GET /api/trace —— 节点级轨迹事件。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    h._success({"events": h.svc.AGENT.tracer.events()})
def handle_tools(h):
    """GET /api/tools —— 已注册工具清单。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    h._success({
        "tools": h.svc.AGENT.tool_specs(),
        "total": len(h.svc.AGENT.tool_specs()),
        "active_groups": sorted(h.svc.AGENT.active_groups) if h.svc.AGENT.active_groups else "all",
    })


def handle_rollback(h, body):
    """POST /api/rollback {thread_id, index} —— 回退到指定节点快照（用户反悔）。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    thread_id = str(body.get("thread_id") or "default")
    try:
        index = int(body.get("index"))
    except (TypeError, ValueError):
        h._error(400, "index 必须是整数", "INVALID_PARAM")
        return
    try:
        result = h.svc.run_async(
            h.svc.AGENT.rollback_thread(thread_id, index), timeout=_API_RUN_TIMEOUT)
        h._success(result)
    except Exception as exc:  # noqa: BLE001
        h._error(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


# ---------------------------------------------------------------------------
# Agent 即编译器（Program / 路由前置）控制端点
# ---------------------------------------------------------------------------

def handle_program(h):
    """GET /api/program —— 查看程序注册表与路由状态。

    可选查询参数：
    - ``thread_id``           仅用于上下文展示（默认 ``default``）。
    - ``message``             若提供，额外返回该消息的路由预览（命中程序 id，或 null 走默认 loop）。

    返回：routing_enabled（运行时开关）、routing_env（SA_PROGRAM_ROUTING 环境变量）、
    programs（已注册程序摘要）、count、可选 route_preview。
    """
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    q = parse_qs(urlparse(h.path).query)
    agent = h.svc.AGENT
    out = {
        "routing_enabled": bool(getattr(agent, "enable_program_routing", False)),
        "routing_env": os.environ.get("SA_PROGRAM_ROUTING", "0"),
        "programs": agent.list_programs(),
        "count": len(getattr(agent, "_programs", {}) or {}),
    }
    msg = (q.get("message") or [None])[0]
    if msg:
        try:
            out["route_preview"] = agent._route_program(msg)
        except Exception as exc:  # noqa: BLE001
            out["route_preview_error"] = f"{type(exc).__name__}: {exc}"
    h._success(out)
def handle_program_post(h, body):
    """POST /api/program —— 程序注册 / 路由开关 / 显式运行 / 路由预览。

    body 动作：
    - ``{"action": "register", "artifact": {...}}``
        或 ``{"action": "register", "path": "/abs/artifact.json"}``
        → 注册程序，返回 {"id", "ok"}。
    - ``{"action": "set_routing", "enabled": true|false}``
        → 运行时切换路由前置，返回 {"enabled"}。
    - ``{"action": "run", "program_id": "...", "thread_id": "...", "message": "...", "model": "?"}``
        → 绕过路由显式编译运行某程序，返回运行结果 dict（异步，受 _API_RUN_TIMEOUT 约束）。
    - ``{"action": "route", "message": "..."}``
        → 仅做路由决策预览，返回 {"program_id"}（命中）或 {"program_id": null}。
    - ``{"action": "baseline", "program_id": "...", "thread_id": "...", "message": "...", "model": "?"}``
        → 跑一次默认 loop（同任务），成本记到 ledger 的 ``loop:<pid>`` 标签下，
          作 amortize 的真分母。返回运行结果 dict。
    - ``{"action": "amortize", "program_id": "...", "runs": 10, "compile_cost": 0, "loop_per_run": null}``
        → 返回该程序的编译摊销曲线（program_cumulative / loop_cumulative / crossover_run）。
          loop_per_run 缺省自动取 ledger 里 ``loop:<pid>`` 均值（需先 baseline 跑过）。
    - ``{"action": "produce", "task": "自然语言任务描述", "tools": [...], "model": "?", "register": false}``
        → Stage 1 生产者：把任务编译成 ProgramArtifact（compiled_by="llm"），返回工件 dict。
          tools 为可选可用工具清单（约束模型只选真实存在的 tool）；register=true 时编译后直接登记。
    - ``{"action": "produce", "task": "...", "run": true, "run_thread": "t1",
        "run_message": "实际要跑的用户话", "register": false}``
        → **重编译回路接真 run**：编译出合法工件后真实执行一次，跑挂了把运行错误喂回重编译，
          直至跑通或重试耗尽。run=true 才触发真实运行（耗 token），缺省只做静态编译。
          run_message 缺省回退 task；run_thread 缺省 "default"。
    """
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    agent = h.svc.AGENT
    action = (body or {}).get("action")
    if action == "register":
        src = body.get("artifact") or body.get("path")
        if src is None:
            h._error(400, "register 需提供 artifact(dict) 或 path(str)", "INVALID_PARAM")
            return
        try:
            pid = agent.register_program(src)
        except Exception as exc:  # noqa: BLE001
            h._error(400, f"register 失败：{type(exc).__name__}: {exc}", "INVALID_PARAM")
            return
        h._success({"id": pid, "ok": True,
                      "routing_enabled": bool(agent.enable_program_routing)})
        return
    if action == "get":
        pid = (body or {}).get("program_id")
        art = agent._programs.get(pid) if pid else None
        if art is None:
            h._error(404, f"程序 {pid or ''} 未在册", "NOT_FOUND")
            return
        h._success({"id": art.id, "artifact": art.model_dump(mode="json")})
        return
    if action == "delete":
        pid = (body or {}).get("program_id")
        if not pid:
            h._error(400, "delete 需提供 program_id", "INVALID_PARAM")
            return
        out = agent.unregister_program(pid)
        h._json(200 if out.get("ok") else 404, out)
        return
    if action == "set_enabled":
        pid = (body or {}).get("program_id")
        enabled = bool(body.get("enabled", False))
        if not pid:
            h._error(400, "set_enabled 需提供 program_id", "INVALID_PARAM")
            return
        out = agent.set_program_enabled(pid, enabled)
        h._json(200 if out.get("ok") else 400, out)
        return
    if action == "update_match":
        pid = (body or {}).get("program_id")
        if not pid:
            h._error(400, "update_match 需提供 program_id", "INVALID_PARAM")
            return
        kw = body.get("keywords")
        rx = body.get("regex")
        if kw is not None and not isinstance(kw, list):
            h._error(400, "keywords 须为字符串数组", "INVALID_PARAM")
            return
        if rx is not None and not isinstance(rx, str):
            h._error(400, "regex 须为字符串（null 表示无正则）", "INVALID_PARAM")
            return
        try:
            out = agent.update_program_match(pid, keywords=kw, regex=rx)
        except Exception as exc:  # noqa: BLE001
            h._error(400, f"update_match 失败：{type(exc).__name__}: {exc}", "INVALID_PARAM")
            return
        h._json(200 if out.get("ok") else 404, out)
        return
    if action == "set_routing":
        enabled = bool(body.get("enabled", False))
        now = agent.set_program_routing(enabled)
        h._success({"enabled": bool(now),
                      "note": "路由前置仅对未运行中的新请求生效；程序需在内存态注册后才可能被命中"})
        return
    if action == "route":
        msg = body.get("message") or ""
        try:
            pid = agent._route_program(msg)
        except Exception as exc:  # noqa: BLE001
            h._error(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
            return
        h._success({"program_id": pid})
        return
    if action == "run":
        pid = body.get("program_id")
        if not pid:
            h._error(400, "run 需提供 program_id", "INVALID_PARAM")
            return
        thread_id = str(body.get("thread_id") or "default")
        message = body.get("message") or ""
        model = body.get("model")
        try:
            result = h.svc.run_async(
                agent.run_program(pid, thread_id, message, model=model),
                timeout=_API_RUN_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            h._error(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
            return
        h._success(result)
        return
    if action == "baseline":
        pid = body.get("program_id")
        if not pid:
            h._error(400, "baseline 需提供 program_id", "INVALID_PARAM")
            return
        thread_id = str(body.get("thread_id") or "default")
        message = body.get("message") or ""
        model = body.get("model")
        try:
            result = h.svc.run_async(
                agent.run_baseline(pid, thread_id, message, model=model),
                timeout=_API_RUN_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            h._error(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
            return
        h._success(result)
        return
    if action == "amortize":
        pid = body.get("program_id")
        if not pid:
            h._error(400, "amortize 需提供 program_id", "INVALID_PARAM")
            return
        try:
            curve = agent.amortize_program(
                pid,
                runs=int(body.get("runs", 10)),
                compile_cost=int(body.get("compile_cost", 0) or 0),
                loop_per_run=(int(body["loop_per_run"]) if body.get("loop_per_run") is not None else None),
            )
        except Exception as exc:  # noqa: BLE001
            h._error(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
            return
        h._success(curve)
        return
    if action == "produce":
        task = (body or {}).get("task") or (body or {}).get("message") or ""
        if not task:
            h._error(400, "produce 需提供 task（任务描述）", "INVALID_PARAM")
            return
        tools = body.get("tools")
        model = body.get("model")
        register = bool(body.get("register", False))
        if bool(body.get("run", False)):
            # 重编译回路接真 run（opt-in，缺省只静态编译）
            run_thread_id = str(body.get("run_thread") or body.get("thread_id") or "default")
            run_message = body.get("run_message") or task
            try:
                result = h.svc.run_async(
                    agent.produce_and_run(
                        task, tools=tools, model=model,
                        run_thread_id=run_thread_id, run_user_message=run_message,
                        register=register),
                    timeout=_API_RUN_TIMEOUT)
            except Exception as exc:  # noqa: BLE001
                h._error(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
                return
            h._success(result)
            return
        try:
            result = h.svc.run_async(
                agent.produce_program(task, tools=tools, model=model, register=register),
                timeout=_API_RUN_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            h._error(502, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")
            return
        h._success(result)
        return
    h._error(400, f"未知 action：{action!r}（支持 register/set_routing/route/run/baseline/amortize/produce）", "INVALID_PARAM")


# ============================================================================
# RAG 检索管理接口
# ============================================================================

def _get_rag_components():
    """获取 RAG 组件（pipeline + document_manager）。"""
    from app.integration import get_integration_state
    from app.rag.document_manager import get_document_manager
    pipeline = get_integration_state().get("rag_pipeline")
    doc_mgr = get_document_manager()
    return pipeline, doc_mgr


def handle_rag_documents(h):
    """GET /api/rag/documents —— 列出 RAG 知识库中的文档。"""
    pipeline, doc_mgr = _get_rag_components()
    if pipeline is None:
        h._error(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
        return
    try:
        docs = doc_mgr.list_documents()
        store = getattr(pipeline, "vector_store", None)
        total_chunks = store.count() if store is not None and hasattr(store, "count") else 0
        h._success({
            "documents": docs,
            "total": len(docs),
            "total_chunks": total_chunks,
            "backend": getattr(pipeline, "vector_store_type", "unknown"),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


def handle_rag_document_detail(h, doc_id):
    """GET /api/rag/documents/{id} —— 获取单个文档详情。"""
    pipeline, doc_mgr = _get_rag_components()
    if pipeline is None:
        h._error(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
        return
    doc = doc_mgr.get_document(doc_id)
    if doc is None:
        h._error(404, f"文档不存在: {doc_id}", "NOT_FOUND")
        return
    # 获取该文档的分块列表
    chunks = []
    store = getattr(pipeline, "vector_store", None)
    if store is not None and hasattr(store, "search_by_metadata"):
        try:
            results = store.search_by_metadata({"doc_id": doc_id})
            chunks = [{"id": r.id, "text": r.text[:200], "metadata": r.metadata} for r in results]
        except Exception:
            pass
    h._success({"document": doc, "chunks": chunks, "chunk_count": len(chunks)})


def handle_rag_delete_document(h, doc_id):
    """DELETE /api/rag/documents/{id} —— 删除文档及其向量分块。"""
    pipeline, doc_mgr = _get_rag_components()
    if pipeline is None:
        h._error(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
        return
    doc = doc_mgr.get_document(doc_id)
    if doc is None:
        h._error(404, f"文档不存在: {doc_id}", "NOT_FOUND")
        return
    try:
        # 从向量存储中删除该文档的所有分块
        store = getattr(pipeline, "vector_store", None)
        if store is not None and hasattr(store, "delete_by_metadata"):
            try:
                store.delete_by_metadata({"doc_id": doc_id})
            except Exception:
                pass
        # 删除元数据
        doc_mgr.delete_document(doc_id)
        # 删除服务器文件（如果存在）
        file_path = doc_mgr.get_docs_dir() / f"{doc_id}_{doc.get('filename', '')}"
        if file_path.exists():
            file_path.unlink()
        h._success({"ok": True, "deleted": doc_id})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


def handle_rag_reindex(h, doc_id):
    """POST /api/rag/documents/{id}/reindex —— 重新向量化文档。"""
    pipeline, doc_mgr = _get_rag_components()
    if pipeline is None:
        h._error(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
        return
    doc = doc_mgr.get_document(doc_id)
    if doc is None:
        h._error(404, f"文档不存在: {doc_id}", "NOT_FOUND")
        return
    try:
        # 读取文件内容
        file_path = doc_mgr.get_docs_dir() / f"{doc_id}_{doc.get('filename', '')}"
        if not file_path.exists():
            h._error(400, "文件不存在，无法重新向量化", "INVALID_STATE")
            return
        content = doc_mgr.parse_file(str(file_path))
        # 删除旧分块
        store = getattr(pipeline, "vector_store", None)
        if store is not None and hasattr(store, "delete_by_metadata"):
            try:
                store.delete_by_metadata({"doc_id": doc_id})
            except Exception:
                pass
        # 重新添加
        chunk_count = pipeline.add_documents(
            [content],
            ids=[doc_id],
            metadata=[{"filename": doc.get("filename"), "doc_id": doc_id}],
        )
        doc_mgr.update_document(doc_id, status="ready", chunk_count=chunk_count)
        h._success({"ok": True, "doc_id": doc_id, "chunk_count": chunk_count})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


def handle_rag_search(h):
    """GET /api/rag/search?q=xxx&top_k=5 —— 检索知识库。"""
    pipeline, _ = _get_rag_components()
    if pipeline is None:
        h._error(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
        return
    q = parse_qs(urlparse(h.path).query)
    query = (q.get("q") or [""])[0]
    top_k = int((q.get("top_k") or ["5"])[0])
    if not query:
        h._error(400, "缺少 q 参数", "INVALID_PARAM")
        return
    try:
        results = pipeline.search(query, top_k=top_k)
        h._success({"query": query, "results": results, "count": len(results)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


def handle_rag_add(h, body):
    """POST /api/rag/documents —— 添加纯文本文档到知识库。"""
    pipeline, doc_mgr = _get_rag_components()
    if pipeline is None:
        h._error(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
        return
    content = body.get("content", "")
    metadata = body.get("metadata", {})
    filename = body.get("filename", "text_input.txt")
    if not content:
        h._error(400, "缺少 content 字段", "INVALID_PARAM")
        return
    try:
        # 先注册文档元数据
        doc = doc_mgr.add_document(
            filename=filename,
            content=content,
            file_size=len(content.encode("utf-8")),
            file_type=".txt",
            metadata=metadata,
        )
        doc_mgr.update_document(doc["id"], status="indexing")
        # 添加到向量存储
        chunk_count = pipeline.add_documents(
            [content],
            ids=[doc["id"]],
            metadata=[{"filename": filename, "doc_id": doc["id"], **metadata}],
        )
        doc_mgr.update_document(doc["id"], status="ready", chunk_count=chunk_count)
        h._success({"ok": True, "doc_id": doc["id"], "chunk_count": chunk_count})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


def _parse_multipart(body: bytes, content_type: str) -> dict:
    """手动解析 multipart/form-data（不依赖已移除的 cgi 模块）。

    Returns:
        {field_name: {"filename": str|None, "content": bytes, "content_type": str}}
    """
    # 从 Content-Type 提取 boundary
    boundary = None
    for part in content_type.split(";"):
        part = part.strip()
        if part.startswith("boundary="):
            boundary = part[len("boundary="):].strip('"')
            break
    if not boundary:
        return {}

    CRLF = b"\x0d\x0a"
    delimiter = ("--" + boundary).encode()
    result = {}

    # 按 delimiter 分割
    sections = body.split(delimiter)

    for section in sections:
        if not section:
            continue
        # 去掉末尾的 CRLF
        if section.endswith(CRLF):
            section = section[:-2]
        # 跳过结束标记和空段
        if section == b"--" or not section.strip():
            continue
        # 分离 headers 和 content（用双 CRLF 分隔）
        header_end = section.find(CRLF + CRLF)
        if header_end == -1:
            continue
        headers_raw = section[:header_end].decode("utf-8", errors="replace")
        content_data = section[header_end + 4:]

        # 解析 headers
        field_name = None
        filename = None
        part_content_type = "text/plain"
        for line in headers_raw.split("\x0d\x0a"):
            line = line.strip()
            if line.lower().startswith("content-disposition:"):
                for param in line.split(";"):
                    param = param.strip()
                    if param.startswith("name="):
                        field_name = param[len("name="):].strip('"')
                    elif param.startswith("filename="):
                        filename = param[len("filename="):].strip('"')
            elif line.lower().startswith("content-type:"):
                part_content_type = line[len("content-type:"):].strip()

        if field_name:
            result[field_name] = {
                "filename": filename,
                "content": content_data,
                "content_type": part_content_type,
            }

    return result


def handle_rag_upload(h, body=None):
    """POST /api/rag/upload —— 上传文件到知识库（multipart/form-data）。

    支持字段：
    - file: 上传的文件（必需）
    - metadata: 可选 JSON 元数据
    """
    pipeline, doc_mgr = _get_rag_components()
    if pipeline is None:
        h._error(503, "RAG 未初始化", "SERVICE_UNAVAILABLE")
        return
    try:
        ctype = h.headers.get("Content-Type", "")
        if "multipart/form-data" not in ctype:
            h._error(400, "需要 multipart/form-data 格式", "INVALID_CONTENT_TYPE")
            return

        # 读取请求体
        content_length = int(h.headers.get("Content-Length", 0))
        if content_length == 0:
            h._error(400, "请求体为空", "INVALID_PARAM")
            return
        body = h.rfile.read(content_length)

        # 手动解析 multipart
        form = _parse_multipart(body, ctype)

        if "file" not in form:
            h._error(400, "缺少 file 字段", "INVALID_PARAM")
            return

        file_field = form["file"]
        filename = file_field["filename"] or "uploaded_file"
        file_data = file_field["content"]
        file_size = len(file_data)

        if file_size == 0:
            h._error(400, "文件内容为空", "INVALID_PARAM")
            return

        # 解析额外元数据
        metadata = {}
        if "metadata" in form:
            try:
                import json
                metadata = json.loads(form["metadata"]["content"].decode("utf-8"))
            except Exception:
                pass

        # 保存文件记录
        doc = doc_mgr.add_document(
            filename=filename,
            content="",
            file_size=file_size,
            file_type=Path(filename).suffix.lower(),
        )
        save_path = doc_mgr.get_docs_dir() / f"{doc['id']}_{filename}"
        with open(save_path, "wb") as f:
            f.write(file_data)
        doc_mgr.update_document(doc["id"], status="indexing")

        # 解析文件并向量化
        text_content = doc_mgr.parse_file(str(save_path))
        if not text_content:
            doc_mgr.update_document(doc["id"], status="error", error="文件解析失败或内容为空")
            h._error(400, "文件解析失败或内容为空", "PARSE_ERROR")
            return

        chunk_result = pipeline.add_documents(
            [text_content],
            ids=[doc["id"]],
            metadata=[{"filename": filename, "doc_id": doc["id"], **metadata}],
        )
        # 兼容不同返回类型
        chunk_count = chunk_result if isinstance(chunk_result, int) else len(chunk_result) if chunk_result else 0

        doc_mgr.update_document(
            doc["id"],
            status="ready",
            chunk_count=chunk_count,
            content_length=len(text_content),
        )

        h._success({
            "ok": True,
            "doc_id": doc["id"],
            "filename": filename,
            "size": file_size,
            "chunk_count": chunk_count,
            "content_length": len(text_content),
            "file_type": Path(filename).suffix.lower(),
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


# ---------- RAG 前缀路由包装函数（处理 /api/rag/documents/{id} 路径参数） ----------

def handle_rag_doc_prefix_get(h, remaining: str):
    """GET /api/rag/documents/{id} 或 /api/rag/documents/{id}/reindex —— 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少文档 ID", "INVALID_PARAM")
        return
    doc_id = parts[0]
    handle_rag_document_detail(h, doc_id)


def handle_rag_doc_prefix_delete(h, remaining: str):
    """DELETE /api/rag/documents/{id} —— 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少文档 ID", "INVALID_PARAM")
        return
    doc_id = parts[0]
    handle_rag_delete_document(h, doc_id)


def handle_rag_doc_prefix_post(h, body, remaining: str):
    """POST /api/rag/documents/{id}/reindex|update —— 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if len(parts) < 2:
        h._error(404, "不支持的操作", "NOT_FOUND")
        return
    doc_id = parts[0]
    action = parts[1]
    if action == "reindex":
        handle_rag_reindex(h, doc_id)
    elif action == "update":
        handle_rag_document_update(h, doc_id, body or {})
    else:
        h._error(404, f"不支持的操作: {action}", "NOT_FOUND")


# ============================================================================
# 多智能体编排接口
# ============================================================================

def handle_orchestration_agents(h):
    """GET /api/orchestration/agents —— 列出可用的预定义角色。"""
    try:
        from app.orchestration import PREDEFINED_ROLES
        agents = [{"name": k, "description": getattr(v, "description", "") or v.system_prompt[:100]} for k, v in PREDEFINED_ROLES.items()]
        h._success({"agents": agents, "count": len(agents)})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "INTERNAL_ERROR")


def handle_orchestration_modes(h):
    """GET /api/orchestration/modes —— 列出可用的编排模式。"""
    h._success({"modes": ["sequential", "parallel", "debate", "vote", "hierarchical"]})
def handle_orchestration_run(h, body):
    """POST /api/orchestration/run —— 运行多智能体编排任务。"""
    task = body.get("task", "")
    mode = body.get("mode", "sequential")
    roles = body.get("roles") or ["researcher", "coder", "critic"]
    if not task:
        h._error(400, "缺少 task 字段", "INVALID_PARAM")
        return
    # 先检查 agent 是否就绪
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    try:
        from app.orchestration import create_role_agent, create_orchestrator
        from app.orchestration.history import get_orchestration_history
        agent = h.svc.AGENT  # 全局 agent 实例
        # 为每个角色创建独立的 agent 实例（clone_agent=True），共享核心资源但隔离状态，
        # 避免多角色共享同一实例时 active_groups/hitl_mode/sensitive 互相覆盖
        agents = [create_role_agent(role, agent=agent, clone_agent=True) for role in roles]
        orchestrator = create_orchestrator(mode, agents)
        import asyncio
        import time
        start_time = time.time()
        result = asyncio.run(orchestrator.run(task))
        duration_ms = (time.time() - start_time) * 1000
        steps = [s if isinstance(s, dict) else {"step": str(s)} for s in getattr(result, "steps", [])]
        # 保存到历史
        history = get_orchestration_history()
        record_id = history.save(
            task=task, mode=mode, roles=roles,
            final_answer=result.final_answer,
            errors=result.errors,
            step_count=len(steps),
            steps=steps,
            status="completed",
            duration_ms=duration_ms,
        )
        h._success({
            "id": record_id,
            "mode": mode,
            "roles": roles,
            "final_answer": result.final_answer,
            "errors": result.errors,
            "step_count": len(steps),
            "duration_ms": duration_ms,
        })
    except Exception as exc:  # noqa: BLE001
        # 失败也保存到历史
        try:
            from app.orchestration.history import get_orchestration_history
            history = get_orchestration_history()
            history.save(
                task=task, mode=mode, roles=roles,
                status="failed",
                error_message=f"{type(exc).__name__}: {exc}",
            )
        except Exception:
            pass
        h._error(500, f"{type(exc).__name__}: {exc}", "ORCHESTRATION_ERROR")



# ============================================================================
# 多智能体编排历史 CRUD 接口
# ============================================================================

def handle_orchestration_history_list(h):
    """GET /api/orchestration/history —— 编排历史列表（分页、模式过滤、搜索）。"""
    try:
        from app.orchestration.history import get_orchestration_history
        q = parse_qs(urlparse(h.path).query)
        mode = (q.get("mode") or [""])[0] or None
        page = max(1, int((q.get("page") or ["1"])[0]))
        page_size = min(100, max(1, int((q.get("page_size") or ["20"])[0])))
        search = (q.get("q") or [""])[0]

        history = get_orchestration_history()
        records, total = history.list(mode=mode, page=page, page_size=page_size, q=search)
        h._success({
            "items": records,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "ORCHESTRATION_ERROR")


def handle_orchestration_history_detail(h, record_id: str):
    """GET /api/orchestration/history/{id} —— 编排历史详情。"""
    try:
        from app.orchestration.history import get_orchestration_history
        history = get_orchestration_history()
        record = history.get(record_id)
        if record is None:
            h._error(404, f"记录不存在: {record_id}", "NOT_FOUND")
            return
        h._success(record)
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "ORCHESTRATION_ERROR")


def handle_orchestration_history_delete(h, record_id: str):
    """DELETE /api/orchestration/history/{id} —— 删除编排历史记录。"""
    try:
        from app.orchestration.history import get_orchestration_history
        history = get_orchestration_history()
        success = history.delete(record_id)
        if not success:
            h._error(404, f"记录不存在: {record_id}", "NOT_FOUND")
            return
        h._success({"id": record_id, "deleted": True})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "ORCHESTRATION_ERROR")


def handle_orchestration_history_prefix_get(h, remaining: str):
    """GET /api/orchestration/history/{id} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少记录 ID", "INVALID_PARAM")
        return
    handle_orchestration_history_detail(h, parts[0])


def handle_orchestration_history_prefix_delete(h, remaining: str):
    """DELETE /api/orchestration/history/{id} 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少记录 ID", "INVALID_PARAM")
        return
    handle_orchestration_history_delete(h, parts[0])



# ============================================================================
# RAG 文档更新接口
# ============================================================================

def handle_rag_document_update(h, doc_id: str, body):
    """PUT /api/rag/documents/{id} —— 更新文档元数据。

    参数：
    - filename: 文件名（可选）
    - description: 描述（可选）
    - metadata: 元数据（可选，合并更新）
    - tags: 标签（可选）
    """
    try:
        from app.rag.document_manager import get_document_manager
        doc_mgr = get_document_manager()
        doc = doc_mgr.get_document(doc_id)
        if doc is None:
            h._error(404, f"文档不存在: {doc_id}", "NOT_FOUND")
            return

        update_fields = {}
        if "filename" in body:
            update_fields["filename"] = body["filename"]
        if "description" in body:
            update_fields["description"] = body["description"]
        if "tags" in body:
            update_fields["tags"] = body["tags"]
        if "metadata" in body and isinstance(body["metadata"], dict):
            existing_meta = doc.get("metadata", {}) or {}
            existing_meta.update(body["metadata"])
            update_fields["metadata"] = existing_meta

        if not update_fields:
            h._error(400, "没有提供要更新的字段", "INVALID_PARAM")
            return

        updated = doc_mgr.update_document(doc_id, **update_fields)
        if updated is None:
            h._error(404, f"文档不存在: {doc_id}", "NOT_FOUND")
            return
        h._success({"document": updated, "updated_fields": list(update_fields.keys())})
    except Exception as exc:  # noqa: BLE001
        h._error(500, f"{type(exc).__name__}: {exc}", "RAG_ERROR")


def handle_rag_doc_prefix_update(h, remaining: str, body):
    """PUT /api/rag/documents/{id} —— 前缀路由包装。"""
    parts = remaining.strip("/").split("/")
    if not parts:
        h._error(400, "缺少文档 ID", "INVALID_PARAM")
        return
    handle_rag_document_update(h, parts[0], body)
