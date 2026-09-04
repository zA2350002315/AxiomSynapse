# -*- coding: utf-8 -*-
"""MCP 连接器中心 HTTP 路由（插件化 P0）。

端点：
- GET    /api/mcp            全量清单（内置 + 自定义/插件，含实时状态与工具表）
- POST   /api/mcp            新增/更新自定义 server（command 或 url），enabled 即热挂载
- POST   /api/mcp/toggle     启用/禁用（运行时 attach/detach，免重启）
- DELETE /api/mcp?name=      删除自定义条目（先 detach 再移出清单）

安全边界：新挂载的工具自动落入能力闸门（capability.json default-deny +
HITL 人审学习），市场/手加的 server 不享有任何豁免。
"""
from __future__ import annotations

import time
from urllib.parse import urlparse, parse_qs
from typing import Any, Dict


def _agent(h):
    err = h.svc.ensure_agent()
    if err:
        h._json(500, {"error": err})
        return None
    return h.svc.AGENT


def _builtin_name_set(agent) -> set:
    """内置 server 名 = 启动时构建的 adapter 名（非 custom-/plugin- 前缀）。"""
    return {a.name for a in getattr(agent, "_adapters", [])
            if not (a.name.startswith("custom-") or a.name.startswith("plugin-"))}


def handle_mcp_list(h):
    """GET /api/mcp —— 连接器全量清单（配置 + 实时状态 + 工具表）。"""
    from app import mcp_config
    agent = _agent(h)
    if agent is None:
        return
    live = {a.name: a for a in getattr(agent, "_adapters", [])}
    reg_tools: Dict[str, list] = {}
    for s in agent.registry.list_tools():
        reg_tools.setdefault(s.source or "", []).append(s.name)

    configured = mcp_config.load_mcp()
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
            "live": aname in live,
            "description": entry.get("description", ""),
            "tools": sorted(reg_tools.get(aname, [])),
            "include_tools": entry.get("include_tools") or [],
        })
    # 内置 server（代码定义，不在 mcp.json 里）：只读呈现 + 可开关
    for aname, ad in live.items():
        if aname in seen_adapters:
            continue
        out.append({
            "name": aname,
            "adapter": aname,
            "kind": "builtin",
            "transport": "http" if getattr(ad, "_url", None) else "stdio",
            "enabled": True,
            "live": True,
            "description": "",
            "tools": sorted(reg_tools.get(aname, [])),
            "include_tools": [],
        })
    h._json(200, {"servers": out})


def _build_custom_adapter(agent, entry: Dict[str, Any]):
    from app import mcp_config
    from app.mcp_adapter import MCPToolAdapter
    aname = mcp_config.adapter_name(str(entry["_cfg_name"]), entry.get("source", "custom"))
    kw = mcp_config.build_adapter_kwargs(entry)
    return MCPToolAdapter(name=aname, **kw)


def handle_mcp_add(h, body):
    """POST /api/mcp —— 新增/更新自定义 server（enabled=true 即热挂载）。"""
    from app import mcp_config
    agent = _agent(h)
    if agent is None:
        return
    name = str(body.get("name") or "").strip()
    entry = {
        "command": str(body.get("command") or "").strip() or None,
        "args": [str(a) for a in (body.get("args") or [])],
        "url": str(body.get("url") or "").strip() or None,
        "env": {str(k): str(v) for k, v in (body.get("env") or {}).items()},
        "include_tools": [str(t) for t in (body.get("include_tools") or [])],
        "enabled": bool(body.get("enabled", True)),
        "description": str(body.get("description") or "")[:200],
        "source": str(body.get("source") or "custom"),
        "added_at": time.time(),
    }
    if not entry["command"] and not entry["url"]:
        h._json(400, {"error": "command（stdio）与 url（HTTP）必须二选一"})
        return
    if entry["source"] not in ("custom", "market", "plugin"):
        entry["source"] = "custom"
    aname = mcp_config.adapter_name(name, entry["source"])
    # 同名内置 server 保护：不允许覆盖产品内置连接器
    if name in _builtin_name_set(agent) and not mcp_config.get(name):
        h._json(400, {"error": f"'{name}' 是内置连接器，不可占用该名字"})
        return
    try:
        mcp_config.upsert(name, entry)
    except ValueError as exc:
        h._json(400, {"error": str(exc)})
        return
    attached = []
    if entry["enabled"]:
        try:
            # 先卸旧的（更新场景），再热挂新的
            if any(a.name == aname for a in getattr(agent, "_adapters", [])):
                h.svc.run_async(agent.remove_mcp_adapter(aname))
            ad = _build_custom_adapter(agent, {**entry, "_cfg_name": name})
            attached = h.svc.run_async(agent.add_mcp_adapter(ad))
        except Exception as exc:  # noqa: BLE001 - 挂载失败回执给前端，清单仍保留
            h._json(200, {"ok": True, "name": name, "attached": [],
                          "warn": f"已保存但热挂载失败（重启后按清单加载）：{exc}"})
            return
    h._json(200, {"ok": True, "name": name, "attached": attached})


def handle_mcp_toggle(h, body):
    """POST /api/mcp/toggle —— 运行时启用/禁用（attach/detach，免重启）。"""
    from app import mcp_config
    agent = _agent(h)
    if agent is None:
        return
    name = str(body.get("name") or "").strip()
    enabled = bool(body.get("enabled"))
    entry = mcp_config.get(name)
    if entry is None:
        # 内置 server 的开关：禁用 = detach；启用 = 按组名重建
        live_names = {a.name for a in getattr(agent, "_adapters", [])}
        if enabled:
            try:
                ads = h.svc.run_async(async_rebuild_builtin(agent, h.svc, name))
                h._json(200, {"ok": True, "name": name, "attached": ads})
            except Exception as exc:  # noqa: BLE001
                h._json(500, {"error": f"重建内置连接器失败：{exc}"})
            return
        if name in live_names:
            h.svc.run_async(agent.remove_mcp_adapter(name))
            h._json(200, {"ok": True, "name": name, "attached": []})
            return
        h._json(404, {"error": f"未知连接器 '{name}'"})
        return
    # 自定义条目
    mcp_config.set_enabled(name, enabled)
    aname = mcp_config.adapter_name(name, entry.get("source", "custom"))
    if not enabled:
        if any(a.name == aname for a in getattr(agent, "_adapters", [])):
            h.svc.run_async(agent.remove_mcp_adapter(aname))
        h._json(200, {"ok": True, "name": name, "attached": []})
        return
    try:
        if any(a.name == aname for a in getattr(agent, "_adapters", [])):
            h.svc.run_async(agent.remove_mcp_adapter(aname))
        ad = _build_custom_adapter(agent, {**entry, "_cfg_name": name})
        attached = h.svc.run_async(agent.add_mcp_adapter(ad))
        h._json(200, {"ok": True, "name": name, "attached": attached})
    except Exception as exc:  # noqa: BLE001
        h._json(500, {"error": f"热挂载失败：{exc}"})


async def async_rebuild_builtin(agent, svc, name: str):
    """按组名重建内置 adapter 并挂载（enable 内置连接器用）。"""
    from app.mcp_servers import build_adapters
    ads = build_adapters(dict(svc.AGENT._env), which=name)
    attached = []
    for ad in ads:
        if ad.name == name:
            attached = await agent.add_mcp_adapter(ad)
    return attached


def handle_mcp_delete(h):
    """DELETE /api/mcp?name= —— 删除自定义条目（先 detach 再移出清单）。"""
    from app import mcp_config
    agent = _agent(h)
    if agent is None:
        return
    q = parse_qs(urlparse(h.path).query)
    name = (q.get("name") or [""])[0].strip()
    entry = mcp_config.get(name)
    if entry is None:
        h._json(400, {"error": "内置连接器不可删除（只能禁用）"})
        return
    aname = mcp_config.adapter_name(name, entry.get("source", "custom"))
    if any(a.name == aname for a in getattr(agent, "_adapters", [])):
        h.svc.run_async(agent.remove_mcp_adapter(aname))
    mcp_config.remove(name)
    h._json(200, {"ok": True, "name": name})
