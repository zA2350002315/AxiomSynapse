# -*- coding: utf-8 -*-
"""MCP 连接器中心 HTTP 路由（原生 FastAPI）。

GET    /api/mcp            全量清单（内置 + 自定义/插件，含实时状态与工具表）
POST   /api/mcp            新增/更新自定义 server（command 或 url），enabled 即热挂载
POST   /api/mcp/toggle     启用/禁用（运行时 attach/detach，免重启）
DELETE /api/mcp?name=      删除自定义条目（先 detach 再移出清单）
"""
from __future__ import annotations

import time
from typing import Any, Dict

from app.bootstrap import await_engine
from fastapi import Depends, Request

from app.infra.http_utils import body_json, fail, get_admin_ctx, ok


def _builtin_name_set(agent) -> set:
    """内置 server 名 = 启动时构建的 adapter 名（非 custom-/plugin- 前缀）。"""
    return {a.name for a in getattr(agent, "_adapters", [])
            if not (a.name.startswith("custom-") or a.name.startswith("plugin-"))}


async def handle_mcp_list(request: Request, ctx=Depends(get_admin_ctx)):
    """GET /api/mcp —— 连接器全量清单。"""
    from app.mcp import config as mcp_config
    err = ctx.ensure_agent()
    if err:
        return fail(500, err, "INTERNAL_ERROR")
    agent = ctx.agent
    live = {a.name: a for a in getattr(agent, "_adapters", [])}
    reg_tools: Dict[str, list] = {}
    for s in agent.registry.list_tools():
        reg_tools.setdefault(s.source or "", []).append(s.name)

    configured = mcp_config.load_mcp()
    pinned_groups = set(agent.active_groups) if agent.active_groups is not None else None
    out = []
    seen_adapters = set()
    for name, entry in configured.items():
        aname = mcp_config.adapter_name(name, entry.get("source", "custom"))
        seen_adapters.add(aname)
        out.append({
            "name": name,
            "adapter": aname,
            "kind": entry.get("source", "custom"),
            "transport": "http" if entry.get("url") else "stdio",
            "enabled": bool(entry.get("enabled", True)),
            "mounted": True if pinned_groups is None else (aname in pinned_groups),
            "live": aname in live,
            "description": entry.get("description", ""),
            "tools": sorted(reg_tools.get(aname, [])),
            "include_tools": entry.get("include_tools") or [],
            "sensitive_tools": entry.get("sensitive_tools") or [],
            "sensitive_all": bool(entry.get("sensitive_all", False)),
        })
    for aname, ad in live.items():
        if aname in seen_adapters:
            continue
        out.append({
            "name": aname,
            "adapter": aname,
            "kind": "builtin",
            "transport": "http" if getattr(ad, "_url", None) else "stdio",
            "enabled": True,
            "mounted": True if pinned_groups is None else (aname in pinned_groups),
            "live": True,
            "description": "",
            "tools": sorted(reg_tools.get(aname, [])),
            "include_tools": [],
        })
    local_tools = sorted(reg_tools.get("", []))
    if local_tools:
        out.insert(0, {
            "name": "内置工具",
            "adapter": "__local__",
            "kind": "builtin",
            "transport": "inproc",
            "enabled": True,
            "live": True,
            "description": "引擎内建本地工具（零子进程常驻）",
            "tools": local_tools,
            "include_tools": [],
        })
    return ok({"servers": out})


def _build_custom_adapter(agent, entry: Dict[str, Any]):
    from app.mcp import config as mcp_config
    from app.mcp.adapter import MCPToolAdapter
    aname = mcp_config.adapter_name(str(entry["_cfg_name"]),
                                   entry.get("source", "custom"))
    kw = mcp_config.build_adapter_kwargs(entry)
    return MCPToolAdapter(name=aname, **kw)


async def handle_mcp_add(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/mcp —— 新增/更新自定义 server（enabled=true 即热挂载）。"""
    from app.mcp import config as mcp_config
    body = await body_json(request)
    err = ctx.ensure_agent()
    if err:
        return fail(500, err, "INTERNAL_ERROR")
    agent = ctx.agent
    name = str(body.get("name") or "").strip()
    entry = {
        "command": str(body.get("command") or "").strip() or None,
        "args": [str(a) for a in (body.get("args") or [])],
        "url": str(body.get("url") or "").strip() or None,
        "env": {str(k): str(v) for k, v in (body.get("env") or {}).items()},
        "include_tools": [str(t) for t in (body.get("include_tools") or [])],
        "sensitive_tools": [str(t) for t in (body.get("sensitive_tools") or [])],
        "sensitive_all": bool(body.get("sensitive_all", False)),
        "enabled": bool(body.get("enabled", True)),
        "description": str(body.get("description") or "")[:200],
        "source": str(body.get("source") or "custom"),
        "added_at": time.time(),
    }
    if not entry["command"] and not entry["url"]:
        return fail(400, "command（stdio）与 url（HTTP）必须二选一", "INVALID_PARAM")
    if entry["source"] not in ("custom", "market", "plugin"):
        entry["source"] = "custom"
    if name in _builtin_name_set(agent) and not mcp_config.get(name):
        return fail(400, f"'{name}' 是内置连接器，不可占用该名字", "INVALID_PARAM")
    try:
        mcp_config.upsert(name, entry)
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    aname = mcp_config.adapter_name(name, entry["source"])
    attached = []
    if not entry["enabled"] and any(a.name == aname for a in getattr(agent, "_adapters", [])):
        await await_engine(agent.remove_mcp_adapter(aname))
    if entry["enabled"]:
        try:
            if any(a.name == aname for a in getattr(agent, "_adapters", [])):
                await await_engine(agent.remove_mcp_adapter(aname))
            ad = _build_custom_adapter(agent, {**entry, "_cfg_name": name})
            attached = await await_engine(agent.add_mcp_adapter(ad))
        except Exception as exc:  # noqa: BLE001
            return ok({"name": name, "attached": [],
                       "warn": f"已保存但热挂载失败（重启后按清单加载）：{exc}"})
    return ok({"name": name, "attached": attached})


async def handle_mcp_toggle(request: Request, ctx=Depends(get_admin_ctx)):
    """POST /api/mcp/toggle —— 运行时启用/禁用（attach/detach）。"""
    from app.mcp import config as mcp_config
    body = await body_json(request)
    err = ctx.ensure_agent()
    if err:
        return fail(500, err, "INTERNAL_ERROR")
    agent = ctx.agent
    name = str(body.get("name") or "").strip()
    enabled = bool(body.get("enabled"))
    entry = mcp_config.get(name)
    if entry is None:
        live_names = {a.name for a in getattr(agent, "_adapters", [])}
        if enabled:
            try:
                ads = await await_engine(async_rebuild_builtin(agent, name))
                return ok({"name": name, "attached": ads})
            except Exception as exc:  # noqa: BLE001
                return fail(500, f"重建内置连接器失败：{exc}", "INTERNAL_ERROR")
        if name in live_names:
            await await_engine(agent.remove_mcp_adapter(name))
            return ok({"name": name, "attached": []})
        return fail(404, f"未知连接器 '{name}'", "NOT_FOUND")
    mcp_config.set_enabled(name, enabled)
    aname = mcp_config.adapter_name(name, entry.get("source", "custom"))
    if not enabled:
        if any(a.name == aname for a in getattr(agent, "_adapters", [])):
            await await_engine(agent.remove_mcp_adapter(aname))
        return ok({"name": name, "attached": []})
    try:
        if any(a.name == aname for a in getattr(agent, "_adapters", [])):
            await await_engine(agent.remove_mcp_adapter(aname))
        ad = _build_custom_adapter(agent, {**entry, "_cfg_name": name})
        attached = await await_engine(agent.add_mcp_adapter(ad))
        return ok({"name": name, "attached": attached})
    except Exception as exc:  # noqa: BLE001
        return fail(500, f"热挂载失败：{exc}", "INTERNAL_ERROR")


async def async_rebuild_builtin(agent, name: str):
    """按组名重建内置 adapter 并挂载（enable 内置连接器用）。"""
    from app.mcp.servers import build_adapters
    ads = build_adapters(dict(agent._env), which=name)
    attached = []
    for ad in ads:
        if ad.name == name:
            attached = await await_engine(agent.add_mcp_adapter(ad))
    return attached


async def handle_mcp_delete(request: Request, ctx=Depends(get_admin_ctx)):
    """DELETE /api/mcp?name= —— 删除自定义条目（先 detach 再移出清单）。"""
    from app.mcp import config as mcp_config
    err = ctx.ensure_agent()
    if err:
        return fail(500, err, "INTERNAL_ERROR")
    agent = ctx.agent
    name = request.query_params.get("name", "").strip()
    entry = mcp_config.get(name)
    if entry is None:
        return fail(400, "内置连接器不可删除（只能禁用）", "INVALID_PARAM")
    aname = mcp_config.adapter_name(name, entry.get("source", "custom"))
    if any(a.name == aname for a in getattr(agent, "_adapters", [])):
        await await_engine(agent.remove_mcp_adapter(aname))
    mcp_config.remove(name)
    return ok({"name": name})
