"""模型 / 配置 / 子 Agent 域 HTTP 路由处理器（从 server.py 外置）。

handler 签名统一 ``def handle_xxx(h, body=None)``；``h`` 为 server.Handler 实例，
共享状态经 ``h.svc`` 访问。
"""
from urllib.parse import urlparse, parse_qs
from typing import Optional

from app.models_config import configured_default_model


def handle_models(h):
    """GET /api/models —— 可用模型列表（引擎启动后路由器已注册）。"""
    h._success({
        "models": h.svc.AGENT.router.available_models() if h.svc.AGENT.router else [],
        # 默认模型来自配置（models.json），无硬编码兜底：引擎实例上的临时模型优先，
        # 否则以配置的 default_model 为准——与 /api/chat 的解析口径保持一致。
        "default": (h.svc.AGENT.model if h.svc.AGENT else None) or configured_default_model(),
    })


def handle_automations(h):
    """GET /api/automations —— 定时任务列表（对齐 automation 能力）。"""
    from app import automation_store
    h._success({"automations": automation_store.list_all()})
def handle_automations_post(h, body=None):
    """POST /api/automations —— 创建 / 启停 / 立即执行。

    body: {name, prompt, schedule} → 创建；{name, enabled} → 启停；{name, run: true} →
    立即执行（把 next_run 拨到现在，调度器下一轮扫描即触发，不阻塞请求）。
    """
    from app import automation_store

    body = body or {}
    name = str(body.get("name") or "").strip()
    if not name:
        h._error(400, "缺少 name", "INVALID_PARAM")
        return
    try:
        if body.get("run"):
            import time as _t
            a = automation_store.get_by_name(name)
            if not a:
                h._error(404, f"任务「{name}」不存在", "NOT_FOUND")
                return
            conn = automation_store._conn()
            try:
                conn.execute("UPDATE automations SET next_run=? WHERE name=?", (_t.time(), name))
                conn.commit()
            finally:
                conn.close()
        elif "enabled" in body and body.get("enabled") is not None \
                and not body.get("prompt") and not body.get("schedule"):
            if automation_store.set_enabled(name, bool(body.get("enabled"))) is None:
                h._error(404, f"任务「{name}」不存在", "NOT_FOUND")
                return
        else:
            automation_store.create(name, str(body.get("prompt") or ""),
                                    str(body.get("schedule") or ""))
    except ValueError as exc:
        h._error(400, str(exc), "INVALID_PARAM")
        return
    h._success({"automations": automation_store.list_all()})
def handle_automations_delete(h):
    """DELETE /api/automations?name=<id> —— 删除定时任务。"""
    from app import automation_store

    qs = parse_qs(urlparse(h.path).query)
    name = (qs.get("name") or [""])[0].strip()
    if not name:
        h._error(400, "缺少 name 参数", "INVALID_PARAM")
        return
    ok = automation_store.delete(name)
    h._json(200 if ok else 404,
            {"automations": automation_store.list_all()} if ok else {"error": "任务不存在"})


def handle_models_config_get(h):
    """GET /api/models-config —— 自定义模型配置（Codex 风格：providers + models）。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    try:
        from app.models_config import load_models, WIRE_APIS
        d = load_models()
        h._success({
            "providers": _sanitize_providers(d.get("providers", {})),
            "models": d.get("models", []),
            "default_model": d.get("default_model"),
            # 生图模型与 chat 模型统一管理（2026-08-29）：purpose:image 条目进同一列表，
            # 默认生图模型同文件标注（default_image_model），前端统一面板展示
            "default_image_model": d.get("default_image_model"),
            "wire_apis": WIRE_APIS,
        })
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def handle_models_config_post(h, body):
    """POST /api/models-config —— 增改自定义模型 / 厂商（即时重注册进运行路由器）。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    try:
        from app.models_config import upsert_provider, upsert_model, set_default_model, load_models
        from app.llm_registry import register_custom_models
        if "provider" in body and body.get("provider"):
            data = upsert_provider(body["provider"])
            if h.svc.AGENT.router:
                register_custom_models(h.svc.AGENT.router, data)
            h._success({"ok": True, "providers": _sanitize_providers(data.get("providers", {})),
                         "models": data.get("models", []), "default_model": data.get("default_model")})
            return
        if "model" in body and body.get("model"):
            data = upsert_model(body["model"])
            if h.svc.AGENT.router:
                register_custom_models(h.svc.AGENT.router, data)
            h._success({"ok": True, "providers": _sanitize_providers(data.get("providers", {})),
                         "models": data.get("models", []), "default_model": data.get("default_model")})
            return
        if "default_model" in body:
            data = set_default_model(body.get("default_model") or None)
            h._success({"ok": True, "providers": _sanitize_providers(data.get("providers", {})),
                         "models": data.get("models", []), "default_model": data.get("default_model")})
            return
        if "connection" in body and body.get("connection"):
            from app.models_config import upsert_connection
            data = upsert_connection(body["connection"])
            if h.svc.AGENT.router:
                register_custom_models(h.svc.AGENT.router, data)
            h._success({"ok": True, "providers": _sanitize_providers(data.get("providers", {})),
                         "models": data.get("models", []), "default_model": data.get("default_model")})
            return
        h._error(400, "需要 provider / model / default_model / connection 字段之一", "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def _sanitize_providers(providers: dict) -> dict:
    """脱敏：api_key 直存于磁盘，任何返回给前端的 providers 都不得回传明文。

    仅以占位符 ``"***"`` 表示是否已配置（前端据此显示 🔑 已配置 / ⚠ 未配置）。
    """
    safe: dict = {}
    for pid, p in (providers or {}).items():
        pc = dict(p)
        if pc.get("api_key"):
            pc["api_key"] = "***"
        safe[pid] = pc
    return safe


def handle_models_discover(h, body):
    """POST /api/models/discover —— 调 /v1/models 自动发现模型列表（body={url, key}）。"""
    try:
        from app.models_config import discover_models
        url = (body.get("url") or "").strip()
        key = (body.get("key") or "").strip()
        if not url:
            h._error(400, "缺少 url 参数", "INVALID_PARAM")
            return
        models = discover_models(url, key)
        h._success({"ok": True, "models": models})
    except ValueError as exc:
        h._error(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def handle_models_test(h, body):
    """POST /api/models/test —— 保存连接/模型前的最小 chat 实测（fail-closed）。

    body: {url, key?, model?, wire_api?}。不落盘、不改配置——纯验证。
    失败回 200 + {ok: false, error}（前端直接展示原因，HTTP 层无错）；
    仅缺 url 参数才回 400。
    """
    try:
        from app.models_config import test_connection
        url = (body.get("url") or "").strip()
        if not url:
            h._error(400, "缺少 url 参数", "INVALID_PARAM")
            return
        result = test_connection(
            url,
            str(body.get("key") or "").strip(),
            str(body.get("model") or "").strip(),
            str(body.get("wire_api") or "chat").strip(),
        )
        h._success(result)
    except ValueError as exc:
        h._error(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001 - 测试失败不应 500，如实回传由前端展示
        h._success({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
def handle_models_config_delete(h):
    """DELETE /api/models-config?kind=&id= —— 删除模型 / 厂商（级联卸载）。"""
    qs = parse_qs(urlparse(h.path).query)
    kind = (qs.get("kind") or ["model"])[0]
    mid = (qs.get("id") or [""])[0]
    if not mid:
        h._error(400, "缺少 id 参数", "INVALID_PARAM")
        return
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    try:
        from app.models_config import delete_provider, delete_model, delete_connection, load_models
        from app.llm_registry import register_custom_models
        if kind == "provider":
            # 先卸载引用该 provider 的模型，再删除 provider 并级联删模型
            before = load_models()
            removed = [m["id"] for m in before.get("models", []) if m.get("provider") == mid]
            data = delete_provider(mid)
            if h.svc.AGENT.router:
                for rm in removed:
                    try:
                        h.svc.AGENT.router.unregister(rm)
                    except Exception:  # noqa: BLE001
                        pass
                register_custom_models(h.svc.AGENT.router, data)
            h._success({"ok": True, "providers": _sanitize_providers(data.get("providers", {})),
                         "models": data.get("models", [])})
        elif kind == "connection":
            # 只删 chat 模型，保留生图条目；provider 仍被生图引用则保留
            before = load_models()
            removed = [m["id"] for m in before.get("models", [])
                       if m.get("provider") == mid and (m.get("purpose") or "chat") != "image"]
            data = delete_connection(mid)
            if h.svc.AGENT.router:
                for rm in removed:
                    try:
                        h.svc.AGENT.router.unregister(rm)
                    except Exception:  # noqa: BLE001
                        pass
                register_custom_models(h.svc.AGENT.router, data)
            h._success({"ok": True, "providers": data.get("providers", {}),
                         "models": data.get("models", [])})
        else:
            data = delete_model(mid)
            if h.svc.AGENT.router:
                h.svc.AGENT.router.unregister(mid)
            h._success({"ok": True, "models": data.get("models", [])})
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def handle_image_config_get(h):
    """GET /api/image-config —— 生图 MCP 的 API 配置（读取即脱敏）。

    backend 记录里的 api_key 可能由直存值或环境变量解析而来，明文回传等于把
    provider 凭据暴露给任何能访问本接口的人。统一走 _sanitize_providers 口径：
    仅以 "***" 表示已配置（前端据此显示 🔑 已配置 / ⚠ 未配置）。
    """
    from app.image_config import load_config
    data = load_config()
    for _b in (data.get("backends") or {}).values():
        if isinstance(_b, dict) and _b.get("api_key"):
            _b["api_key"] = "***"
    h._success(data)
def handle_image_config_post(h, body):
    """POST /api/image-config —— 增改生图后端。"""
    try:
        from app.image_config import upsert_backend, set_default
        if "backend" in body and body.get("backend"):
            data = upsert_backend(body["backend"])
            h._success({"ok": True, "backends": data.get("backends", {}), "default": data.get("default")})
            return
        if "default" in body:
            data = set_default(body.get("default") or None)
            h._success({"ok": True, "backends": data.get("backends", {}), "default": data.get("default")})
            return
        h._error(400, "需要 backend / default 字段之一", "INVALID_PARAM")
    except ValueError as exc:
        h._error(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def handle_image_config_delete(h):
    """DELETE /api/image-config?id= —— 删除生图后端。"""
    qs = parse_qs(urlparse(h.path).query)
    bid = (qs.get("id") or [""])[0]
    if not bid:
        h._error(400, "缺少 id 参数", "INVALID_PARAM")
        return
    try:
        from app.image_config import delete_backend
        data = delete_backend(bid)
        h._success({"ok": True, "backends": data.get("backends", {}), "default": data.get("default")})
    except Exception as exc:  # noqa: BLE001
        h._error(500, str(exc), "INTERNAL_ERROR")


def handle_settings_get(h):
    """GET /api/settings —— 运行设置（步数熔断 / HITL / 工作目录）。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    from app.settings_store import load_runtime_settings
    from app.agent_engine.guard_mixin import get_lock_thresholds, _LOCK_TIER_PRESETS
    _rs = load_runtime_settings()
    _th = get_lock_thresholds()
    h._success({
        "max_steps": h.svc.AGENT.max_steps,
        "hitl_mode": h.svc.AGENT.hitl_mode,
        "workdir": h._current_workdir(),
        "max_context_tokens": getattr(h.svc.AGENT, "max_context_tokens", 24000),
        "tool_lock_tier": _rs.get("tool_lock_tier", "medium"),
        "tool_lock_thresholds": _th,
        "tool_lock_presets": _LOCK_TIER_PRESETS,
    })


def handle_settings_post(h, body):
    """POST /api/settings —— 运行设置（即时生效 + 落盘 runtime_settings.json）。"""
    err = h.svc.ensure_agent()
    if err:
        h._error(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
        return
    if body.get("max_steps") is not None:
        try:
            h.svc.AGENT.set_max_steps(int(body["max_steps"]))
            from app.settings_store import save_runtime_settings
            save_runtime_settings(max_steps=h.svc.AGENT.max_steps)  # 落盘，重启后保持
        except (TypeError, ValueError):
            h._error(400, "max_steps 必须是整数", "INVALID_PARAM")
            return
    if body.get("hitl_mode") is not None:
        h.svc.AGENT.set_hitl_mode(str(body["hitl_mode"]))
        from app.hitl_config import save_hitl
        save_hitl(h.svc.AGENT.hitl_mode)  # 落盘 hitl_config.json，重启后保持
    if body.get("max_context_tokens") is not None:
        try:
            v = int(body["max_context_tokens"])
            if not 2000 <= v <= 200000:
                h._error(400, "max_context_tokens 需在 2000-200000 之间", "INVALID_PARAM")
                return
            h.svc.AGENT.max_context_tokens = v  # 普通属性，运行时直接生效（LLM 调用前预算）
            from app.settings_store import save_runtime_settings
            save_runtime_settings(max_context_tokens=v)  # 落盘，重启后保持
        except (TypeError, ValueError):
            h._error(400, "max_context_tokens 必须是整数", "INVALID_PARAM")
            return
    if body.get("tool_lock_tier") is not None:
        _tier = str(body["tool_lock_tier"]).lower()
        if _tier not in ("weak", "medium", "strict"):
            h._error(400, "tool_lock_tier 必须是 weak/medium/strict", "INVALID_PARAM")
            return
        from app.settings_store import save_runtime_settings
        save_runtime_settings(tool_lock_tier=_tier)
    if body.get("workdir") is not None:
        err2 = h._set_workdir(str(body["workdir"]))
        if err2:
            h._error(400, err2, "INVALID_PARAM")
            return
    from app.settings_store import load_runtime_settings
    from app.agent_engine.guard_mixin import get_lock_thresholds, _LOCK_TIER_PRESETS
    _rs = load_runtime_settings()
    _th = get_lock_thresholds()
    h._success({
        "max_steps": h.svc.AGENT.max_steps,
        "hitl_mode": h.svc.AGENT.hitl_mode,
        "workdir": h._current_workdir(),
        "max_context_tokens": getattr(h.svc.AGENT, "max_context_tokens", 24000),
        "tool_lock_tier": _rs.get("tool_lock_tier", "medium"),
        "tool_lock_thresholds": _th,
        "tool_lock_presets": _LOCK_TIER_PRESETS,
    })


def handle_workers_get(h):
    """GET /api/workers —— 子 Agent 配置列表 + 运行状态。"""
    from app.workers_mgr import AVAILABLE_TOOLS
    items = h.svc.load_workers()
    h._success({
        "workers": items,
        "running": h.svc.WORKERS.running(),
        "available_tools": [
            {"name": t["name"], "desc": t["desc"], "readonly": t["readonly"]}
            for t in AVAILABLE_TOOLS
        ],
    })


def handle_worker_save(h, body):
    """POST /api/workers —— 创建/更新子 Agent（即时生效：启用则启动/重启，停用则停止）。"""
    wid = str(body.get("id") or "").strip()
    if not wid or not all(c.isalnum() or c in "_-" for c in wid):
        h._error(400, "id 必须为非空 ASCII（字母数字/_/-）", "INVALID_PARAM")
        return
    name = str(body.get("name") or wid).strip()[:20]
    prompt = str(body.get("prompt") or "").strip()[:2000]
    if not prompt:
        h._error(400, "prompt 不能为空（子 Agent 的职责描述）", "INVALID_PARAM")
        return
    tools = [t for t in body.get("tools", []) if isinstance(t, str)]
    enabled = bool(body.get("enabled", True))
    # 子 Agent 独立模型（为空 = 沿用全局默认）；务必持久化 + 传给启动命令
    model = str(body.get("model") or "").strip()[:60]

    items = h.svc.load_workers()
    idx = next((i for i, c in enumerate(items) if c.get("id") == wid), None)
    cfg = {"id": wid, "name": name, "prompt": prompt, "tools": tools,
           "enabled": enabled, "model": model}
    if idx is None:
        items.append(cfg)
    else:
        items[idx] = cfg
    h.svc.save_workers(items)

    # 即时生效：启用则启动/重启，停用则停止
    try:
        if enabled:
            if wid in h.svc.WORKERS.running():
                h.svc.run_async(h.svc.WORKERS.stop(h.svc.AGENT, wid))
                h.svc.run_async(h.svc.WORKERS.start(h.svc.AGENT, cfg))
            else:
                h.svc.run_async(h.svc.WORKERS.start(h.svc.AGENT, cfg))
        else:
            h.svc.run_async(h.svc.WORKERS.stop(h.svc.AGENT, wid))
    except Exception as exc:  # noqa: BLE001 - 子 Agent 失败不影响主引擎
        h._error(502, f"子 Agent 应用失败: {exc}", "INTERNAL_ERROR")
        return
    h._success({"ok": True, "worker": cfg, "running": h.svc.WORKERS.running()})
def handle_worker_delete(h):
    """DELETE /api/workers?id= —— 删除子 Agent 配置并停止运行。"""
    qs = parse_qs(urlparse(h.path).query)
    wid = (qs.get("id") or [""])[0]
    if not wid:
        h._error(400, "缺少 id 参数", "INVALID_PARAM")
        return
    items = h.svc.load_workers()
    items = [c for c in items if c.get("id") != wid]
    h.svc.save_workers(items)
    h.svc.run_async(h.svc.WORKERS.stop(h.svc.AGENT, wid))
    h._success({"ok": True, "running": h.svc.WORKERS.running()})