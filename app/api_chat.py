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

# 引擎 run 的 API 层等待上限（秒）。仅为兜底安全网——真正的执行预算在引擎侧
# （max_steps / token 熔断 / 回合收集预算）。此前硬编码 300s 会腰斩合法的长编排
# （实测：comfyui img2img 全流程 5m23s，300s 处被杀 → 引擎异常被吞 → 静默降级
# 纯聊天，模型看不到任何工具上下文，产出"要不要我帮你跑"式作文）。
_API_RUN_TIMEOUT = float(os.environ.get("SA_API_TIMEOUT", "900"))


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
        {"ts": ts, "text": h.svc._mask_log(text), "level": level, "seq": seq,
         "f": f or {}}
        for ts, text, level, seq, f in items[offset:offset + limit]
    ]
    h._json(200, {"entries": entries, "total": total, "offset": offset, "limit": limit})



# ---------------------------------------------------------------------------
# 日志行 → 评测用例草稿（2026-09-04）
# ---------------------------------------------------------------------------
_DRAFTS_PATH = Path(__file__).resolve().parents[1] / "eval" / "golden_drafts.json"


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
        h._json(400, {"error": "text 不能为空"})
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
    print(f"[golden] 起草用例 {draft['id']}（{fields.get('tag') or 'log'}）", flush=True)
    h._json(200, {"ok": True, "draft": draft, "total_drafts": len(data["cases"])})


def handle_golden_drafts(h):
    """GET /api/golden/drafts —— 列出草稿（人工确认后迁移到正式评测集）。"""
    if not _DRAFTS_PATH.exists():
        h._json(200, {"cases": [], "total": 0})
        return
    try:
        data = json.loads(_DRAFTS_PATH.read_text(encoding="utf-8"))
        cases = data.get("cases") or []
        h._json(200, {"cases": cases, "total": len(cases)})
    except Exception as exc:  # noqa: BLE001
        h._json(200, {"cases": [], "total": 0, "error": str(exc)})


def handle_golden_draft_action(h, body):
    """POST /api/golden/draft-action —— {id, action: "promote"|"delete"}。

    promote：草稿迁入 eval/golden_set.json 正式评测集（id 冲突自动加后缀），
    同时从草稿列表移除；delete：直接丢弃草稿。
    """
    body = body or {}
    did = str(body.get("id") or "")
    action = str(body.get("action") or "")
    if not did or action not in ("promote", "delete"):
        h._json(400, {"error": "需要 id 与 action（promote/delete）"})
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
        h._json(404, {"error": f"草稿 {did} 不存在"})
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
    print(f"[golden] 草稿 {did} -> {action}", flush=True)
    h._json(200, {"ok": True, "action": action, "promoted": promoted,
                  "total_drafts": len(cases)})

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
            result = h.svc.run_async(h.svc.AGENT.run(thread_id, user_msg, model=model), timeout=_API_RUN_TIMEOUT)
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
        result = h.svc.run_async(h.svc.AGENT.resume(thread_id, decision=decision, note=note), timeout=_API_RUN_TIMEOUT)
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


def handle_context(h):
    """GET /api/context?thread_id= —— 上下文水位（最近一次 LLM 输入规模）。

    语义：used = 最近一次 llm_node 的 prompt_tokens（真实输入规模，含系统+工具+历史）；
    ref = 参考窗口 128k（业界主流长上下文档位，非模型硬限制，仅作水位标尺）。
    """
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    q = parse_qs(urlparse(h.path).query)
    thread_id = (q.get("thread_id") or [""])[0]
    used = 0
    try:
        for e in reversed(h.svc.AGENT.tracer.events()):
            if (e.get("thread_id") == thread_id and e.get("node") == "llm_node"
                    and e.get("status") == "ok" and e.get("usage")):
                used = int((e["usage"] or {}).get("prompt_tokens") or 0)
                if used:
                    break
    except Exception:  # noqa: BLE001 - 遥测读取失败不阻塞
        used = 0
    ref = 128000
    h._json(200, {"used": used, "ref": ref,
                  "pct": round(used / ref * 100, 1) if used else 0})


def handle_metrics(h):
    """GET /api/metrics —— 今日运行指标聚合（文档 §4.5 监控最小闭环）。

    数据源 = tracer 内存事件（当日）：LLM 调用数/输入 token、工具成败、
    超时数、P95 节点耗时、涉及线程数。聚合而非留原始流水（流水在日志环）。
    """
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    today = time.strftime("%Y-%m-%d")
    m = {"tasks": 0, "llm_calls": 0, "prompt_tokens": 0,
         "tool_ok": 0, "tool_fail": 0, "timeouts": 0, "errors": 0,
         "p95_ms": 0}
    durs: list = []
    threads: set = set()
    try:
        for e in h.svc.AGENT.tracer.events():
            if not str(e.get("ts", "")).startswith(today):
                continue
            if e.get("thread_id"):
                threads.add(e["thread_id"])
            if e.get("event") == "node_end":
                if e.get("node") == "llm_node" and e.get("status") == "ok":
                    m["llm_calls"] += 1
                    m["prompt_tokens"] += int((e.get("usage") or {}).get("prompt_tokens") or 0)
                if e.get("status") == "error":
                    m["errors"] += 1
                d = e.get("duration_ms")
                if d:
                    durs.append(float(d))
            t = e.get("tool")
            if t:
                if t.get("ok"):
                    m["tool_ok"] += 1
                else:
                    m["tool_fail"] += 1
                    if "timeout" in str(t.get("error") or "").lower():
                        m["timeouts"] += 1
    except Exception:  # noqa: BLE001 - 遥测聚合失败返回已收集部分
        pass
    m["tasks"] = len(threads)
    if durs:
        durs.sort()
        m["p95_ms"] = int(durs[min(len(durs) - 1, int(len(durs) * 0.95))])
    h._json(200, m)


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


def handle_graph(h):
    """GET /api/graph?format=mermaid|dot —— 导出当前图拓扑（调试/文档）。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    q = parse_qs(urlparse(h.path).query)
    fmt = (q.get("format") or ["mermaid"])[0].lower()
    if fmt not in ("mermaid", "dot"):
        fmt = "mermaid"
    try:
        text = export_graph(h.svc.AGENT, fmt)
    except Exception as exc:  # noqa: BLE001
        h._json(502, {"error": f"{type(exc).__name__}: {exc}"})
        return
    h._json(200, {"format": fmt, "graph": text})


def handle_rollback_points(h):
    """GET /api/rollback-points?thread_id= —— 列出可回退的节点快照点。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    q = parse_qs(urlparse(h.path).query)
    thread_id = (q.get("thread_id") or ["default"])[0]
    try:
        points = h.svc.AGENT.list_rollback_points(thread_id)
    except Exception as exc:  # noqa: BLE001
        h._json(502, {"error": f"{type(exc).__name__}: {exc}"})
        return
    h._json(200, {"thread_id": thread_id, "count": len(points), "points": points})


def handle_rollback(h, body):
    """POST /api/rollback {thread_id, index} —— 回退到指定节点快照（用户反悔）。"""
    err = h.svc.ensure_agent()
    if err:
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    thread_id = str(body.get("thread_id") or "default")
    try:
        index = int(body.get("index"))
    except (TypeError, ValueError):
        h._json(400, {"error": "index 必须是整数"})
        return
    try:
        result = h.svc.run_async(
            h.svc.AGENT.rollback_thread(thread_id, index), timeout=_API_RUN_TIMEOUT)
        h._json(200, result)
    except Exception as exc:  # noqa: BLE001
        h._json(502, {"error": f"{type(exc).__name__}: {exc}"})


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
        h._json(503, {"error": "agent 未就绪", "detail": err})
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
    h._json(200, out)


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
        h._json(503, {"error": "agent 未就绪", "detail": err})
        return
    agent = h.svc.AGENT
    action = (body or {}).get("action")
    if action == "register":
        src = body.get("artifact") or body.get("path")
        if src is None:
            h._json(400, {"error": "register 需提供 artifact(dict) 或 path(str)"})
            return
        try:
            pid = agent.register_program(src)
        except Exception as exc:  # noqa: BLE001
            h._json(400, {"error": f"register 失败：{type(exc).__name__}: {exc}"})
            return
        h._json(200, {"id": pid, "ok": True,
                      "routing_enabled": bool(agent.enable_program_routing)})
        return
    if action == "get":
        pid = (body or {}).get("program_id")
        art = agent._programs.get(pid) if pid else None
        if art is None:
            h._json(404, {"error": f"程序 {pid or ''} 未在册"})
            return
        h._json(200, {"id": art.id, "artifact": art.model_dump(mode="json")})
        return
    if action == "delete":
        pid = (body or {}).get("program_id")
        if not pid:
            h._json(400, {"error": "delete 需提供 program_id"})
            return
        out = agent.unregister_program(pid)
        h._json(200 if out.get("ok") else 404, out)
        return
    if action == "set_enabled":
        pid = (body or {}).get("program_id")
        enabled = bool(body.get("enabled", False))
        if not pid:
            h._json(400, {"error": "set_enabled 需提供 program_id"})
            return
        out = agent.set_program_enabled(pid, enabled)
        h._json(200 if out.get("ok") else 400, out)
        return
    if action == "update_match":
        pid = (body or {}).get("program_id")
        if not pid:
            h._json(400, {"error": "update_match 需提供 program_id"})
            return
        kw = body.get("keywords")
        rx = body.get("regex")
        if kw is not None and not isinstance(kw, list):
            h._json(400, {"error": "keywords 须为字符串数组"})
            return
        if rx is not None and not isinstance(rx, str):
            h._json(400, {"error": "regex 须为字符串（null 表示无正则）"})
            return
        try:
            out = agent.update_program_match(pid, keywords=kw, regex=rx)
        except Exception as exc:  # noqa: BLE001
            h._json(400, {"error": f"update_match 失败：{type(exc).__name__}: {exc}"})
            return
        h._json(200 if out.get("ok") else 404, out)
        return
    if action == "set_routing":
        enabled = bool(body.get("enabled", False))
        now = agent.set_program_routing(enabled)
        h._json(200, {"enabled": bool(now),
                      "note": "路由前置仅对未运行中的新请求生效；程序需在内存态注册后才可能被命中"})
        return
    if action == "route":
        msg = body.get("message") or ""
        try:
            pid = agent._route_program(msg)
        except Exception as exc:  # noqa: BLE001
            h._json(502, {"error": f"{type(exc).__name__}: {exc}"})
            return
        h._json(200, {"program_id": pid})
        return
    if action == "run":
        pid = body.get("program_id")
        if not pid:
            h._json(400, {"error": "run 需提供 program_id"})
            return
        thread_id = str(body.get("thread_id") or "default")
        message = body.get("message") or ""
        model = body.get("model")
        try:
            result = h.svc.run_async(
                agent.run_program(pid, thread_id, message, model=model),
                timeout=_API_RUN_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            h._json(502, {"error": f"{type(exc).__name__}: {exc}"})
            return
        h._json(200, result)
        return
    if action == "baseline":
        pid = body.get("program_id")
        if not pid:
            h._json(400, {"error": "baseline 需提供 program_id"})
            return
        thread_id = str(body.get("thread_id") or "default")
        message = body.get("message") or ""
        model = body.get("model")
        try:
            result = h.svc.run_async(
                agent.run_baseline(pid, thread_id, message, model=model),
                timeout=_API_RUN_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            h._json(502, {"error": f"{type(exc).__name__}: {exc}"})
            return
        h._json(200, result)
        return
    if action == "amortize":
        pid = body.get("program_id")
        if not pid:
            h._json(400, {"error": "amortize 需提供 program_id"})
            return
        try:
            curve = agent.amortize_program(
                pid,
                runs=int(body.get("runs", 10)),
                compile_cost=int(body.get("compile_cost", 0) or 0),
                loop_per_run=(int(body["loop_per_run"]) if body.get("loop_per_run") is not None else None),
            )
        except Exception as exc:  # noqa: BLE001
            h._json(502, {"error": f"{type(exc).__name__}: {exc}"})
            return
        h._json(200, curve)
        return
    if action == "produce":
        task = (body or {}).get("task") or (body or {}).get("message") or ""
        if not task:
            h._json(400, {"error": "produce 需提供 task（任务描述）"})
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
                h._json(502, {"error": f"{type(exc).__name__}: {exc}"})
                return
            h._json(200, result)
            return
        try:
            result = h.svc.run_async(
                agent.produce_program(task, tools=tools, model=model, register=register),
                timeout=_API_RUN_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            h._json(502, {"error": f"{type(exc).__name__}: {exc}"})
            return
        h._json(200, result)
        return
    h._json(400, {"error": f"未知 action：{action!r}（支持 register/set_routing/route/run/baseline/amortize/produce）"})
