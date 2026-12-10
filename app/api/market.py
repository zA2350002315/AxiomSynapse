# -*- coding: utf-8 -*-
"""市场 HTTP 路由（原生 FastAPI）：浏览 / 一键安装 / 卸载。"""
from __future__ import annotations

from app.bootstrap import await_engine
from fastapi import Depends, Request

from app.http_utils import body_json, fail, get_admin_ctx, ok


async def handle_market_list(request: Request, ctx=Depends(get_admin_ctx)):
    from app import market_lib
    query = request.query_params.get("q", "")
    try:
        limit = int(request.query_params.get("limit", "24"))
    except ValueError:
        limit = 24
    res = market_lib.list_market(query=query, limit=max(1, min(limit, 60)))
    items = (res.get("items") or []) if isinstance(res, dict) else (res or [])
    degraded = res.get("degraded") if isinstance(res, dict) else None
    return ok({"items": items, "count": len(items),
               "sources": ["curated", "registry"], "degraded": degraded})


async def handle_market_install(request: Request, ctx=Depends(get_admin_ctx)):
    from app import market_lib, mcp_config
    body = await body_json(request)
    err = ctx.ensure_agent()
    if err:
        return fail(500, err, "INTERNAL_ERROR")
    agent = ctx.agent
    item_id = str(body.get("id") or "").strip()
    if not item_id:
        return fail(400, "id 不能为空", "INVALID_PARAM")
    env = {str(k): str(v) for k, v in (body.get("env") or {}).items()}
    placeholders = {str(k): str(v) for k, v in (body.get("placeholders") or {}).items()}
    include_tools = [str(t) for t in (body.get("include_tools") or [])]
    try:
        entry = market_lib.install(item_id, env=env, placeholders=placeholders,
                                   include_tools=include_tools)
    except ValueError as exc:
        return fail(400, str(exc), "INVALID_PARAM")
    try:
        from app.mcp_adapter import MCPToolAdapter
        aname = mcp_config.adapter_name(item_id, "market")
        if any(a.name == aname for a in getattr(agent, "_adapters", [])):
            await await_engine(agent.remove_mcp_adapter(aname))
        ad = MCPToolAdapter(name=aname, **mcp_config.build_adapter_kwargs(entry))
        attached = await await_engine(agent.add_mcp_adapter(ad))
    except Exception as exc:  # noqa: BLE001
        return ok({"id": item_id, "attached": [],
                   "warn": f"已写入清单，但热挂载失败（重启后按清单加载）：{exc}"})
    return ok({"id": item_id, "attached": attached,
               "hint": f"已安装 {item_id}，挂载 {len(attached)} 个工具"})


async def handle_market_delete(request: Request, ctx=Depends(get_admin_ctx)):
    from app import mcp_config
    err = ctx.ensure_agent()
    if err:
        return fail(500, err, "INTERNAL_ERROR")
    agent = ctx.agent
    name = request.query_params.get("name", "").strip()
    entry = mcp_config.get(name)
    if entry is None:
        return fail(400, "该连接器不在自定义清单中（内置连接器只能禁用）", "INVALID_PARAM")
    aname = mcp_config.adapter_name(name, entry.get("source", "custom"))
    if any(a.name == aname for a in getattr(agent, "_adapters", [])):
        await await_engine(agent.remove_mcp_adapter(aname))
    mcp_config.remove(name)
    return ok({"name": name})
