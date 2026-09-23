# -*- coding: utf-8 -*-
"""模型 / 配置 / 设置 / 子 Agent 域 HTTP 路由（原生 FastAPI）。"""
from fastapi import Depends, Request

from app.http_utils import (body_json, current_workdir, fail, get_auth_ctx,
                            ok, set_workdir)
from app.models_config import configured_default_model


async def handle_models(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/models —— 可用模型列表。"""
    agent = ctx.agent
    return ok({
        "models": agent.router.available_models() if agent and agent.router else [],
        "default": (agent.model if agent else None) or configured_default_model(),
    })


async def handle_automations(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/automations —— 定时任务列表。"""
    from app import automation_store
    return ok({"automations": automation_store.list_all()})


async def handle_automations_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/automations —— 创建 / 启停 / 立即执行。"""
    from app import automation_store
    body = await body_json(request)
    name = str(body.get("name") or "").strip()
    if not name:
        return fail(400, "缺少 name", "INVALID_PARAM")
    try:
        if body.get("run"):
            import time as _t
            if not automation_store.get_by_name(name):
                return fail(404, f"任务「{name}」不存在", "NOT_FOUND")
            conn = automation_store._conn()
            try:
                conn.execute("UPDATE automations SET next_run=? WHERE name=?",
                             (_t.time(), name))
                conn.commit()
            finally:
                conn.close()
        elif "enabled" in body and body.get("enabled") is not None \
                and not body.get("prompt") and not body.get("schedule"):
            if automation_store.set_enabled(name, bool(body.get("enabled"))) is None:
                return fail(404, f"任务「{name}」不存在", "NOT_FOUND")
        else:
            automation_store.create(name, str(body.get("prompt") or ""),
                                    str(body.get("schedule") or ""))
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    return ok({"automations": automation_store.list_all()})


async def handle_automations_delete(request: Request, ctx=Depends(get_auth_ctx)):
    """DELETE /api/automations?name=<id> —— 删除定时任务。"""
    from app import automation_store
    name = request.query_params.get("name", "").strip()
    if not name:
        return fail(400, "缺少 name 参数", "INVALID_PARAM")
    deleted = automation_store.delete(name)
    if deleted:
        return ok({"automations": automation_store.list_all()})
    return fail(404, "任务不存在", "NOT_FOUND")


def _sanitize_providers(providers: dict) -> dict:
    """脱敏：返回前端的 providers 不回传明文 api_key，仅以 "***" 占位。"""
    safe: dict = {}
    for pid, p in (providers or {}).items():
        pc = dict(p)
        if pc.get("api_key"):
            pc["api_key"] = "***"
        safe[pid] = pc
    return safe


async def handle_models_config_get(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/models-config —— 自定义模型配置。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    try:
        from app.models_config import load_models, WIRE_APIS
        from app.config import get_config
        d = load_models()
        allow_edit = get_config().security.allow_model_config_edit
        return ok({
            "providers": _sanitize_providers(d.get("providers", {})),
            "models": d.get("models", []),
            "default_model": d.get("default_model"),
            "default_image_model": d.get("default_image_model"),
            "wire_apis": WIRE_APIS,
            "allow_edit": allow_edit,
        })
    except Exception as exc:  # noqa: BLE001
        return fail(500, str(exc), "INTERNAL_ERROR")


async def handle_models_config_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/models-config —— 增改模型 / 厂商（即时重注册进路由器）。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    # 生产环境只读检查
    from app.config import get_config
    if not get_config().security.allow_model_config_edit:
        return fail(403, "生产环境不允许修改模型配置，请通过环境变量配置",
                    "FORBIDDEN",
                    details={"hint": "请设置 SA_SECURITY__ALLOW_MODEL_CONFIG_EDIT=true 开启编辑"})
    body = await body_json(request)
    try:
        from app.models_config import (upsert_provider, upsert_model,
                                      set_default_model, load_models)
        from app.llm_registry import register_custom_models
        agent = ctx.agent
        if body.get("provider"):
            data = upsert_provider(body["provider"])
            if agent.router:
                register_custom_models(agent.router, data)
            return ok({"providers": _sanitize_providers(data.get("providers", {})),
                       "models": data.get("models", []),
                       "default_model": data.get("default_model")})
        if body.get("model"):
            data = upsert_model(body["model"])
            if agent.router:
                register_custom_models(agent.router, data)
            return ok({"providers": _sanitize_providers(data.get("providers", {})),
                       "models": data.get("models", []),
                       "default_model": data.get("default_model")})
        if "default_model" in body:
            data = set_default_model(body.get("default_model") or None)
            return ok({"providers": _sanitize_providers(data.get("providers", {})),
                       "models": data.get("models", []),
                       "default_model": data.get("default_model")})
        if body.get("connection"):
            from app.models_config import upsert_connection
            data = upsert_connection(body["connection"])
            if agent.router:
                register_custom_models(agent.router, data)
            return ok({"providers": _sanitize_providers(data.get("providers", {})),
                       "models": data.get("models", []),
                       "default_model": data.get("default_model")})
        return fail(400,
                    "需要 provider / model / default_model / connection 字段之一",
                    "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, str(exc), "INTERNAL_ERROR")


async def handle_models_discover(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/models/discover —— 调 /v1/models 自动发现模型列表。"""
    body = await body_json(request)
    try:
        from app.models_config import discover_models
        url = (body.get("url") or "").strip()
        if not url:
            return fail(400, "缺少 url 参数", "INVALID_PARAM")
        return ok({"models": discover_models(url, (body.get("key") or "").strip())})
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, str(exc), "INTERNAL_ERROR")


async def handle_models_test(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/models/test —— 保存前最小 chat 实测（fail-closed）。"""
    body = await body_json(request)
    try:
        from app.models_config import test_connection
        url = (body.get("url") or "").strip()
        if not url:
            return fail(400, "缺少 url 参数", "INVALID_PARAM")
        result = test_connection(
            url,
            str(body.get("key") or "").strip(),
            str(body.get("model") or "").strip(),
            str(body.get("wire_api") or "chat").strip(),
        )
        return ok(result)
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return ok({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


async def handle_models_config_delete(request: Request, ctx=Depends(get_auth_ctx)):
    """DELETE /api/models-config?kind=&id= —— 删除模型 / 厂商（级联卸载）。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    kind = request.query_params.get("kind", "model")
    mid = request.query_params.get("id", "")
    if not mid:
        return fail(400, "缺少 id 参数", "INVALID_PARAM")
    try:
        from app.models_config import (delete_provider, delete_model,
                                      delete_connection, load_models)
        from app.llm_registry import register_custom_models
        agent = ctx.agent
        if kind == "provider":
            before = load_models()
            removed = [m["id"] for m in before.get("models", [])
                       if m.get("provider") == mid]
            data = delete_provider(mid)
            if agent.router:
                for rm in removed:
                    try:
                        agent.router.unregister(rm)
                    except Exception:  # noqa: BLE001
                        pass
                register_custom_models(agent.router, data)
            return ok({"providers": _sanitize_providers(data.get("providers", {})),
                       "models": data.get("models", [])})
        if kind == "connection":
            before = load_models()
            removed = [m["id"] for m in before.get("models", [])
                       if m.get("provider") == mid
                       and (m.get("purpose") or "chat") != "image"]
            data = delete_connection(mid)
            if agent.router:
                for rm in removed:
                    try:
                        agent.router.unregister(rm)
                    except Exception:  # noqa: BLE001
                        pass
                register_custom_models(agent.router, data)
            return ok({"providers": data.get("providers", {}),
                       "models": data.get("models", [])})
        data = delete_model(mid)
        if agent.router:
            agent.router.unregister(mid)
        return ok({"models": data.get("models", [])})
    except Exception as exc:  # noqa: BLE001
        return fail(500, str(exc), "INTERNAL_ERROR")


async def handle_image_config_get(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/image-config —— 生图配置（读取即脱敏）。"""
    from app.image_config import load_config
    data = load_config()
    for _b in (data.get("backends") or {}).values():
        if isinstance(_b, dict) and _b.get("api_key"):
            _b["api_key"] = "***"
    return ok(data)


async def handle_image_config_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/image-config —— 增改生图后端。"""
    body = await body_json(request)
    try:
        from app.image_config import upsert_backend, set_default
        if body.get("backend"):
            data = upsert_backend(body["backend"])
            return ok({"backends": data.get("backends", {}),
                       "default": data.get("default")})
        if "default" in body:
            data = set_default(body.get("default") or None)
            return ok({"backends": data.get("backends", {}),
                       "default": data.get("default")})
        return fail(400, "需要 backend / default 字段之一", "INVALID_PARAM")
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    except Exception as exc:  # noqa: BLE001
        return fail(500, str(exc), "INTERNAL_ERROR")


async def handle_image_config_delete(request: Request, ctx=Depends(get_auth_ctx)):
    """DELETE /api/image-config?id= —— 删除生图后端。"""
    bid = request.query_params.get("id", "")
    if not bid:
        return fail(400, "缺少 id 参数", "INVALID_PARAM")
    try:
        from app.image_config import delete_backend
        data = delete_backend(bid)
        return ok({"backends": data.get("backends", {}),
                   "default": data.get("default")})
    except Exception as exc:  # noqa: BLE001
        return fail(500, str(exc), "INTERNAL_ERROR")


def _settings_payload(agent) -> dict:
    from app.settings_store import load_runtime_settings
    from app.agent_engine.guard_mixin import (get_lock_thresholds,
                                              _LOCK_TIER_PRESETS)
    rs = load_runtime_settings()
    return {
        "max_steps": agent.max_steps,
        "hitl_mode": agent.hitl_mode,
        "workdir": current_workdir(),
        "max_context_tokens": getattr(agent, "max_context_tokens", 24000),
        "tool_lock_tier": rs.get("tool_lock_tier", "medium"),
        "tool_lock_thresholds": get_lock_thresholds(),
        "tool_lock_presets": _LOCK_TIER_PRESETS,
    }


async def handle_settings_get(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/settings —— 运行设置。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    return ok(_settings_payload(ctx.agent))


async def handle_settings_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/settings —— 运行设置（即时生效 + 落盘）。"""
    body = await body_json(request)
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE",
                    details={"detail": err})
    agent = ctx.agent
    if body.get("max_steps") is not None:
        try:
            agent.set_max_steps(int(body["max_steps"]))
            from app.settings_store import save_runtime_settings
            save_runtime_settings(max_steps=agent.max_steps)
        except (TypeError, ValueError):
            return fail(400, "max_steps 必须是整数", "INVALID_PARAM")
    if body.get("hitl_mode") is not None:
        agent.set_hitl_mode(str(body["hitl_mode"]))
        from app.hitl_config import save_hitl
        save_hitl(agent.hitl_mode)
    if body.get("max_context_tokens") is not None:
        try:
            v = int(body["max_context_tokens"])
            if not 2000 <= v <= 200000:
                return fail(400, "max_context_tokens 需在 2000-200000 之间",
                            "INVALID_PARAM")
            agent.max_context_tokens = v
            from app.settings_store import save_runtime_settings
            save_runtime_settings(max_context_tokens=v)
        except (TypeError, ValueError):
            return fail(400, "max_context_tokens 必须是整数", "INVALID_PARAM")
    if body.get("tool_lock_tier") is not None:
        tier = str(body["tool_lock_tier"]).lower()
        if tier not in ("weak", "medium", "strict"):
            return fail(400, "tool_lock_tier 必须是 weak/medium/strict",
                        "INVALID_PARAM")
        from app.settings_store import save_runtime_settings
        save_runtime_settings(tool_lock_tier=tier)
    if body.get("workdir") is not None:
        werr = set_workdir(str(body["workdir"]))
        if werr:
            return fail(400, werr, "INVALID_PARAM")
    return ok(_settings_payload(agent))


async def handle_workers_get(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/workers —— 子 Agent 配置列表 + 运行状态。"""
    from app.workers_mgr import AVAILABLE_TOOLS
    return ok({
        "workers": ctx.svc.load_workers(),
        "running": ctx.workers.running(),
        "available_tools": [
            {"name": t["name"], "desc": t["desc"], "readonly": t["readonly"]}
            for t in AVAILABLE_TOOLS
        ],
    })


async def handle_worker_save(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/workers —— 创建/更新子 Agent（即时生效）。"""
    body = await body_json(request)
    wid = str(body.get("id") or "").strip()
    if not wid or not all(c.isalnum() or c in "_-" for c in wid):
        return fail(400, "id 必须为非空 ASCII（字母数字/_/-）", "INVALID_PARAM")
    cfg = {
        "id": wid,
        "name": str(body.get("name") or wid).strip()[:20],
        "prompt": str(body.get("prompt") or "").strip()[:2000],
        "tools": [t for t in body.get("tools", []) if isinstance(t, str)],
        "enabled": bool(body.get("enabled", True)),
        "model": str(body.get("model") or "").strip()[:60],
    }
    if not cfg["prompt"]:
        return fail(400, "prompt 不能为空（子 Agent 的职责描述）", "INVALID_PARAM")
    items = ctx.svc.load_workers()
    idx = next((i for i, c in enumerate(items) if c.get("id") == wid), None)
    if idx is None:
        items.append(cfg)
    else:
        items[idx] = cfg
    ctx.svc.save_workers(items)
    try:
        if cfg["enabled"]:
            if wid in ctx.workers.running():
                await ctx.workers.stop(ctx.agent, wid)
            await ctx.workers.start(ctx.agent, cfg)
        else:
            await ctx.workers.stop(ctx.agent, wid)
    except Exception as exc:  # noqa: BLE001
        return fail(502, f"子 Agent 应用失败: {exc}", "INTERNAL_ERROR")
    return ok({"worker": cfg, "running": ctx.workers.running()})


async def handle_worker_delete(request: Request, ctx=Depends(get_auth_ctx)):
    """DELETE /api/workers?id= —— 删除子 Agent 配置并停止运行。"""
    wid = request.query_params.get("id", "")
    if not wid:
        return fail(400, "缺少 id 参数", "INVALID_PARAM")
    items = [c for c in ctx.svc.load_workers() if c.get("id") != wid]
    ctx.svc.save_workers(items)
    await ctx.workers.stop(ctx.agent, wid)
    return ok({"running": ctx.workers.running()})



# ============================================================================
# 第三方服务 key（Tavily 等）
# ============================================================================

async def handle_service_keys_get(request: Request, ctx=Depends(get_auth_ctx)):
    """GET /api/service-keys —— 列出第三方服务 key 配置状态。"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
    try:
        from app.config.models import SERVICE_KEY_DEFS, list_service_keys
        configured = list_service_keys()
        services = []
        for d in SERVICE_KEY_DEFS:
            services.append({
                "id": d["id"],
                "label": d["label"],
                "desc": d.get("desc", ""),
                "env_key": d.get("env_key", ""),
                "configured": bool(configured.get(d["id"])),
            })
        return ok({"services": services})
    except Exception as exc:
        return fail(500, str(exc), "INTERNAL_ERROR")


async def handle_service_keys_post(request: Request, ctx=Depends(get_auth_ctx)):
    """POST /api/service-keys —— 设置第三方服务 key。body: {name, key}"""
    err = ctx.ensure_agent()
    if err:
        return fail(503, "agent 未就绪", "SERVICE_UNAVAILABLE", details={"detail": err})
    from app.config import get_config
    if not get_config().security.allow_model_config_edit:
        return fail(403, "生产环境不允许修改配置", "FORBIDDEN")
    body = await body_json(request)
    name = (body.get("name") or "").strip()
    key = body.get("key", "")
    if not name:
        return fail(400, "name 不能为空", "BAD_REQUEST")
    try:
        from app.config.models import set_service_key, SERVICE_KEY_DEFS
        valid_ids = {d["id"] for d in SERVICE_KEY_DEFS}
        if name not in valid_ids:
            return fail(400, f"未知服务: {name}", "BAD_REQUEST", details={"valid": sorted(valid_ids)})
        set_service_key(name, key)
        return ok({"name": name, "configured": bool(key)})
    except Exception as exc:
        return fail(500, str(exc), "INTERNAL_ERROR")
