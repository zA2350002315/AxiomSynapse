# -*- coding: utf-8 -*-
"""MCP/技能市场（插件化 P1）：发现与一键安装。

设计要点：
- **双源**：精选榜（本地策展，中文描述 + 凭据声明，可信可控）＋ 官方 Registry
  （registry.modelcontextprotocol.io 全量 server.json 流，长尾可搜）。
- **零污染安装**：PyPI 包走 ``uvx <pkg>``、npm 包走 ``npx -y <pkg>``——不往本项目的
  venv 里塞依赖（避免再出现 mcp-server-fetch 与 mcp 版本互踩那种环境事故）。
- **参数不暴露给用户**：命令与参数由清单（server.json / 精选榜）声明，用户只填
  必要凭据（API Key / 路径 / 连接串）。
- 安装 = 写 mcp.json 条目 + 运行时热挂载（与连接器共用一套生命周期）。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from app import mcp_config

REGISTRY_URL = "https://registry.modelcontextprotocol.io/v0/servers"
_CURATED_FILE = Path(__file__).resolve().parent / "market_curated.json"
_TIMEOUT = 20.0


def curated() -> List[Dict[str, Any]]:
    try:
        data = json.loads(_CURATED_FILE.read_text(encoding="utf-8"))
        return [it for it in (data.get("items") or []) if it.get("id")]
    except Exception:  # noqa: BLE001
        return []


def _registry_get(params: Dict[str, Any]) -> Dict[str, Any]:
    url = REGISTRY_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _normalize_registry(raw: Dict[str, Any]) -> Dict[str, Any]:
    """server.json → 市场条目（与精选榜同构）。"""
    srv = raw.get("server") or {}
    pkgs = srv.get("packages") or []
    remotes = srv.get("remotes") or []
    pk = pkgs[0] if pkgs else {}
    item: Dict[str, Any] = {
        "source": "registry",
        "title": srv.get("title") or srv.get("name") or "",
        "description": srv.get("description") or "",
        "registryType": pk.get("registryType") or "",
        "identifier": pk.get("identifier") or "",
        "version": srv.get("version") or pk.get("version") or "",
    }
    if remotes and not pkgs:
        item["url"] = remotes[0].get("url") or ""
        item["transport"] = "http"
    elif item["registryType"] == "npm":
        item["command"] = "npx"
        item["args"] = ["-y", item["identifier"]]
        item["transport"] = "stdio"
    else:  # pypi / 其他：走 uvx（零污染、自动解析 console script）
        item["command"] = "uvx"
        item["args"] = [item["identifier"]] if item["identifier"] else []
        item["transport"] = "stdio"
    env_keys = []
    for e in (pk.get("environmentVariables") or []):
        name = e.get("name") if isinstance(e, dict) else str(e)
        if name:
            env_keys.append(name)
    item["env_keys"] = env_keys
    return item


def list_market(query: str = "", limit: int = 24) -> List[Dict[str, Any]]:
    """市场列表：精选榜优先 + 官方 Registry 补齐（去重、标注已安装）。"""
    installed = set(mcp_config.load_mcp().keys())
    out: List[Dict[str, Any]] = []
    q = (query or "").strip().lower()
    for it in curated():
        if q and q not in json.dumps(it, ensure_ascii=False).lower():
            continue
        item = dict(it)
        item.setdefault("source", "curated")
        item["installed"] = item["id"] in installed
        out.append(item)
    if len(out) < limit:
        try:
            raw = _registry_get({"limit": max(1, min(limit - len(out), 50))})
            for row in raw.get("servers") or []:
                item = _normalize_registry(row)
                if not item["identifier"] and not item.get("url"):
                    continue
                item["id"] = item["identifier"] or (item.get("url") or "")[:40]
                if q and q not in json.dumps(item, ensure_ascii=False).lower():
                    continue
                item["installed"] = item["id"] in installed
                out.append(item)
        except Exception:  # noqa: BLE001 - 官方源不可达时仍返回精选榜
            pass
    return out[: max(1, limit)]


def resolve(item_id: str, query_hint: str = "") -> Optional[Dict[str, Any]]:
    """按 id 解析出可安装条目（先精选榜，再查官方源）。"""
    for it in curated():
        if it["id"] == item_id:
            item = dict(it)
            item.setdefault("source", "curated")
            return item
    try:
        raw = _registry_get({"limit": 100})
        for row in raw.get("servers") or []:
            item = _normalize_registry(row)
            if (item.get("identifier") or "") == item_id or (item.get("url") or "").startswith(item_id):
                item["id"] = item_id
                return item
    except Exception:  # noqa: BLE001
        return None
    return None


def install(item_id: str, *, env: Optional[Dict[str, str]] = None,
            placeholders: Optional[Dict[str, str]] = None,
            include_tools: Optional[List[str]] = None) -> Dict[str, Any]:
    """安装市场条目 → 写 mcp.json 清单（source=market），返回条目（不负责挂载）。

    占位符替换：args 里的 ``{path}``/``{dsn}`` 由 placeholders 提供；缺失占位符
    直接报错（避免带着空参数启动子进程）。
    """
    item = resolve(item_id)
    if item is None:
        raise ValueError(f"市场里找不到「{item_id}」")
    args = [str(a) for a in (item.get("args") or [])]
    ph = placeholders or {}
    filled = []
    for a in args:
        if a.startswith("{") and a.endswith("}"):
            key = a[1:-1]
            if key not in ph:
                raise ValueError(f"缺少必填参数 {a}（{item.get('title') or item_id} 需要它才能启动）")
            filled.append(str(ph[key]))
        else:
            filled.append(a)
    entry: Dict[str, Any] = {
        "command": item.get("command") or None,
        "args": filled,
        "url": item.get("url") or None,
        "env": {k: str(v) for k, v in (env or {}).items()},
        "include_tools": [str(t) for t in (include_tools or [])],
        "enabled": True,
        "description": item.get("description") or "",
        "source": "market",
        "market_id": item_id,
        "added_at": 0.0,
    }
    import time
    entry["added_at"] = time.time()
    if not entry["command"] and not entry["url"]:
        raise ValueError("该条目既无命令也无 URL，无法安装")
    mcp_config.upsert(item_id, entry)
    return entry
