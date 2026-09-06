# -*- coding: utf-8 -*-
"""市场 HTTP 路由（插件化 P1）：浏览 / 一键安装 / 卸载。

- GET  /api/market?q=            市场列表（精选榜 + 官方 Registry，标注已安装）
- POST /api/market/install       一键安装：写清单 + 运行时热挂载（免重启）
- DELETE /api/market?name=       卸载（先注销工具再移出清单）

安装落地的工具自动落入能力闸门（default-deny + 人审学习），市场来源不享豁免。
"""
from __future__ import annotations

from urllib.parse import urlparse, parse_qs


def _agent(h):
    err = h.svc.ensure_agent()
    if err:
        h._error(500, err, "INTERNAL_ERROR")
        return None
    return h.svc.AGENT


def handle_market_list(h):
    from app import market_lib
    q = parse_qs(urlparse(h.path).query)
    query = (q.get("q") or [""])[0]
    try:
        limit = int((q.get("limit") or ["24"])[0])
    except ValueError:
        limit = 24
    res = market_lib.list_market(query=query, limit=max(1, min(limit, 60)))
    items = (res.get("items") or []) if isinstance(res, dict) else (res or [])
    degraded = res.get("degraded") if isinstance(res, dict) else None
    h._success({"items": items, "count": len(items),
                  "sources": ["curated", "registry"], "degraded": degraded})


def handle_market_install(h, body):
    from app import market_lib, mcp_config
    agent = _agent(h)
    if agent is None:
        return
    item_id = str(body.get("id") or "").strip()
    if not item_id:
        h._error(400, "id 不能为空", "INVALID_PARAM")
        return
    env = {str(k): str(v) for k, v in (body.get("env") or {}).items()}
    placeholders = {str(k): str(v) for k, v in (body.get("placeholders") or {}).items()}
    include_tools = [str(t) for t in (body.get("include_tools") or [])]
    try:
        entry = market_lib.install(item_id, env=env, placeholders=placeholders,
                                   include_tools=include_tools)
    except ValueError as exc:
        h._error(400, str(exc), "INVALID_PARAM")
        return
    # 热挂载（与自定义连接器共用生命周期：add_mcp_adapter）
    try:
        from app.mcp_adapter import MCPToolAdapter
        aname = mcp_config.adapter_name(item_id, "market")
        if any(a.name == aname for a in getattr(agent, "_adapters", [])):
            h.svc.run_async(agent.remove_mcp_adapter(aname))
        ad = MCPToolAdapter(name=aname, **mcp_config.build_adapter_kwargs(entry))
        attached = h.svc.run_async(agent.add_mcp_adapter(ad))
    except Exception as exc:  # noqa: BLE001 - 挂载失败：清单已存，告知可重启重试
        h._success({"ok": True, "id": item_id, "attached": [],
                      "warn": f"已写入清单，但热挂载失败（重启后按清单加载）：{exc}"})
        return
    h._json(200, {"ok": True, "id": item_id, "attached": attached,
                  "hint": f"已安装 {item_id}，挂载 {len(attached)} 个工具"})


def handle_market_delete(h):
    """卸载市场安装的连接器（与自定义条目同一套 detach + 移出清单逻辑）。"""
    from app import mcp_config
    agent = _agent(h)
    if agent is None:
        return
    name = (parse_qs(urlparse(h.path).query).get("name") or [""])[0].strip()
    entry = mcp_config.get(name)
    if entry is None:
        h._error(400, "该连接器不在自定义清单中（内置连接器只能禁用）", "INVALID_PARAM")
        return
    aname = mcp_config.adapter_name(name, entry.get("source", "custom"))
    if any(a.name == aname for a in getattr(agent, "_adapters", [])):
        h.svc.run_async(agent.remove_mcp_adapter(aname))
    mcp_config.remove(name)
    h._success({"ok": True, "name": name})