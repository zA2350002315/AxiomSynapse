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

2026-09-06 取数口径修复（此前"数据来源不稳"的真因）：
- **搜索下推**：Registry 原生支持 ``?search=``，旧实现只传 ``limit``，导致搜索退化成
  "在本地抓到的前 N 条里子串碰运气"——实测 ``q=github`` 返回 0 条。
- **canonical id**：旧实现 remote 型用 ``url[:40]`` 当 id，而 Registry 按
  (name, version) 返回、同一 server 多版本重复出现 → 前 3 条 id 完全相同，
  ``resolve``/``upsert``/卸载全部张冠李戴。改为 ``name@version``（唯一）。
- **同 name 多版本去重**：只保留最新版本，消除列表里的重复条目。
- **降级可见**：上游不可达时返回 ``degraded`` 原因，不再静默只给精选榜。
- **旧 id 兼容**：``resolve()`` 保留别名回落（url 前缀 / identifier），已安装的
  旧条目不会失效；显式升级走 ``migrate_market_ids()``。
"""
from __future__ import annotations

import json
from app.state_schema import sp
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from app import mcp_config

REGISTRY_URL = "https://registry.modelcontextprotocol.io/v0/servers"
_CURATED_FILE = Path(__file__).resolve().parents[1] / "market_curated.json"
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
        return json.loads(resp.read().decode())


def _ver_key(v: str) -> List[Any]:
    """版本号排序键（数字段优先于非数字段；解析失败退化为字符串比较）。"""
    out: List[Any] = []
    for p in re.split(r"[.\-+]", str(v or "")):
        out.append((0, int(p)) if p.isdigit() else (1, p))
    return out


def _ver_gt(a: str, b: str) -> bool:
    try:
        return _ver_key(a) > _ver_key(b)
    except Exception:  # noqa: BLE001
        return str(a or "") > str(b or "")


def _dedupe_latest(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """同一 server 的多个版本只保留最新（Registry 按 name+version 返回多条）。

    实测：默认列表前 3 条是同一 server 的不同版本，旧实现用 url[:40] 当 id 时
    三条 id 完全相同 → 列表重复 + resolve/覆盖错版本。
    """
    best: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for it in items:
        key = str(it.get("name") or it.get("id") or "")
        if not key:
            continue
        if key not in best:
            best[key] = it
            order.append(key)
        elif _ver_gt(str(it.get("version") or ""), str(best[key].get("version") or "")):
            best[key] = it
    return [best[k] for k in order]


def _normalize_registry(raw: Dict[str, Any]) -> Dict[str, Any]:
    """server.json → 市场条目（与精选榜同构）。"""
    srv = raw.get("server") or {}
    pkgs = srv.get("packages") or []
    remotes = srv.get("remotes") or []
    pk = pkgs[0] if pkgs else {}
    name = str(srv.get("name") or "")
    version = str(srv.get("version") or pk.get("version") or "")
    item: Dict[str, Any] = {
        "source": "registry",
        "name": name,
        "version": version,
        "title": srv.get("title") or srv.get("name") or "",
        "description": srv.get("description") or "",
        "registryType": pk.get("registryType") or "",
        "identifier": pk.get("identifier") or "",
    }
    # canonical id 必须唯一：优先 name@version（同 server 多版本也不会撞车），
    # 退化到 name，再退化到**完整** URL（旧实现截断 40 字符 → 前缀相同的 URL 撞车）
    if name and version:
        item["id"] = f"{name}@{version}"
    elif name:
        item["id"] = name
    elif remotes:
        item["id"] = str(remotes[0].get("url") or "")
    else:
        item["id"] = str(pk.get("identifier") or "")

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
        env_name = e.get("name") if isinstance(e, dict) else str(e)
        if env_name:
            env_keys.append(env_name)
    item["env_keys"] = env_keys
    return item


def _matches(item: Dict[str, Any], q: str) -> bool:
    """本地二次精筛（上游已按 search 过滤，这里兜一层短 id/标题命中）。"""
    if not q:
        return True
    return q in json.dumps(item, ensure_ascii=False).lower()


def list_market(query: str = "", limit: int = 24) -> Dict[str, Any]:
    """市场列表：精选榜优先 + 官方 Registry 补齐（去重、标注已安装）。

    返回 ``{"items": [...], "degraded": Optional[str]}``——上游不可达时 items 只含
    精选榜且 degraded 说明原因（旧实现静默吞异常，用户以为市场就这么点东西）。
    """
    installed = set(mcp_config.load_mcp().keys())
    out: List[Dict[str, Any]] = []
    q = (query or "").strip().lower()
    degraded: Optional[str] = None

    for it in curated():
        if q and q not in json.dumps(it, ensure_ascii=False).lower():
            continue
        item = dict(it)
        item.setdefault("source", "curated")
        item["installed"] = item.get("id") in installed
        out.append(item)

    if len(out) < limit:
        try:
            want = max(1, min(limit - len(out), 50))
            params: Dict[str, Any] = {"limit": want}
            if q:
                params["search"] = q  # 搜索下推：Registry 原生支持
            raw = _registry_get(params)
            rows = _dedupe_latest(
                [_normalize_registry(r) for r in (raw.get("servers") or [])])
            for item in rows:
                if not item.get("id"):
                    continue
                if not _matches(item, q):
                    continue
                item["installed"] = item["id"] in installed
                out.append(item)
        except Exception as exc:  # noqa: BLE001 - 上游不可达时降级但**可见**
            degraded = f"官方 Registry 暂不可用（{type(exc).__name__}），以下仅精选榜"

    return {"items": out[: max(1, limit)], "degraded": degraded}


def resolve(item_id: str, query_hint: str = "") -> Optional[Dict[str, Any]]:
    """按 id 解析可安装条目（先精选榜，再查官方源）。

    匹配优先级：精确 id / canonical name → 别名回落（旧 id：url 前缀或
    identifier）。别名回落保证改动前已安装的旧条目不会失效。
    """
    for it in curated():
        if it.get("id") == item_id:
            item = dict(it)
            item.setdefault("source", "curated")
            return item
    def _lookup(params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            raw = _registry_get(params)
        except Exception:  # noqa: BLE001
            return None
        rows = _dedupe_latest(
            [_normalize_registry(r) for r in (raw.get("servers") or [])])
        # 1) 精确：新 canonical id 或 canonical name
        for item in rows:
            if item.get("id") == item_id or item.get("name") == item_id:
                return item
        # 2) 别名回落：旧 id（url 前缀 / package identifier）
        for item in rows:
            if item_id and (item.get("url") or "").startswith(item_id):
                return item
            if item_id and item.get("identifier") == item_id:
                return item
        return None

    # 关键词/包名 → 搜索下推（Registry 原生 search，旧实现只遍历默认前 100 条）
    if item_id and "://" not in item_id:
        hit = _lookup({"limit": 50, "search": item_id})
        if hit:
            return hit
    # 兜底：默认列表。覆盖两类场景——① URL 型旧 id（把 URL 当搜索词上游必然搜不到）；
    # ② search 无结果，但条目在默认分页前 100 内。
    return _lookup({"limit": 100})


def migrate_market_ids(dry_run: bool = True) -> Dict[str, Any]:
    """把 mcp.json 里 source=market 的旧 id 升级为 canonical id（name@version）。

    旧条目靠 ``resolve()`` 的别名回落仍可用（不会失效），本函数做**显式升级**：
    写回 mcp.json 使后续 resolve/卸载走精确匹配。改键名会改变 adapter 名，
    已热挂载的连接器需重启或重新挂载才生效。

    ``dry_run=True``（默认）只报告不落盘。
    """
    report: Dict[str, Any] = {
        "dry_run": bool(dry_run), "checked": 0, "legacy": 0, "migrated": 0,
        "planned": [], "failed": [],
    }
    cfg = mcp_config.load_mcp() or {}
    for key, entry in (cfg or {}).items():
        if not isinstance(entry, dict) or entry.get("source") != "market":
            continue
        report["checked"] += 1
        mid = str(entry.get("market_id") or key or "")
        if "@" in mid:  # 已是新 canonical id
            continue
        report["legacy"] += 1
        item = resolve(mid)
        new_id = (item or {}).get("id") or ""
        if not new_id:
            report["failed"].append({"from": mid, "reason": "Registry 中解析不到"})
            continue
        report["planned"].append({"from": mid, "to": new_id})
        if dry_run:
            continue
        try:
            new_entry = dict(entry)
            new_entry["market_id"] = new_id
            mcp_config.upsert(new_id, new_entry)
            if new_id != key:
                mcp_config.remove(key)
            report["migrated"] += 1
        except Exception as exc:  # noqa: BLE001
            report["failed"].append({"from": mid, "to": new_id,
                                     "reason": f"{type(exc).__name__}: {exc}"})
    return report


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
        # 存 canonical id：旧条目 market_id 可能仍是 url[:40]，迁移见 migrate_market_ids
        "market_id": item.get("id") or item_id,
        "market_version": item.get("version") or "",
        "added_at": 0.0,
    }
    import time
    entry["added_at"] = time.time()
    if not entry["command"] and not entry["url"]:
        raise ValueError("该条目既无命令也无 URL，无法安装")
    mcp_config.upsert(item_id, entry)
    return entry
