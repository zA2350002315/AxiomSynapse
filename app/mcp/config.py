# -*- coding: utf-8 -*-
"""mcp.json —— 自定义 MCP server 清单（连接器中心的配置层，P0）。

设计（2026-09-03 插件化方案 P0）：
- ``mcp.json`` 是**用户自定义/市场安装的 MCP server 唯一事实源**（内置 server
  仍由代码定义，属产品功能不走此清单）。
- 条目 schema（对齐 MCP 生态习惯，stdio 与 Streamable HTTP 二选一）::

    {
      "name":     "my-fetch",                  # 唯一标识（adapter 名由此派生）
      "command":  "D:/.../uvx.exe",             # stdio：可执行文件（uvx 隔离，避免与主 venv mcp 2.x 互踩）
      "args":     ["mcp-server-fetch"],
      "url":      null,                         # 或 http(s) Streamable HTTP
      "env":      {},                           # 注入子进程的额外环境变量
      "include_tools": [],                      # 工具白名单（空=全量）
      "enabled":  true,
      "description": "人类可读描述",
      "source":   "custom",                     # custom（手加）/ plugin（Agent Plugins 1.0 迁移）/ market（市场安装）
      "added_at": 1788400000.0
    }

- 迁移：首次 load 时若旧 ``plugins_mcp.json``（Agent Plugins 1.0）有条目而
  mcp.json 没有，自动并入（source="plugin"），旧文件保留不动（回滚安全）。
- adapter 命名规则（确定性，无状态）：source=plugin → ``plugin-<name>``，
  其余 → ``custom-<name>``。运行时 attach/detach 用同一函数派生。
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_ROOT = Path(__file__).resolve().parents[2]
MCP_FILE = _ROOT / "mcp.json"
_LEGACY_PLUGINS_FILE = _ROOT / "plugins_mcp.json"


def adapter_name(name: str, source: str = "custom") -> str:
    """清单名 → 运行时 adapter 名（确定性映射，attach/detach 共用）。"""
    return f"plugin-{name}" if source == "plugin" else f"custom-{name}"


def load_mcp(*, migrate: bool = True) -> Dict[str, Dict[str, Any]]:
    """读取 mcp.json（首次自动从 plugins_mcp.json 迁移）。返回 {name: entry}。"""
    data: Dict[str, Dict[str, Any]] = {}
    try:
        raw = json.loads(MCP_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = {k: v for k, v in raw.items() if isinstance(v, dict)}
        else:
            logging.getLogger(__name__).warning(
                "[mcp] mcp.json 顶层结构不是对象（%s），自定义连接器全部忽略",
                type(raw).__name__)
    except FileNotFoundError:
        pass  # 从未配置过：空表起步，正常路径
    except Exception as exc:  # noqa: BLE001 - 损坏不阻断内置 adapters，但必须留痕
        # 此前静默 {} 会让用户配置的连接器凭空消失且无任何线索（2026-09-11 Bug4）
        logging.getLogger(__name__).warning(
            "[mcp] mcp.json 读取/解析失败，自定义连接器本次不加载: %s: %s",
            type(exc).__name__, exc)
        data = {}
    if migrate and not data:
        legacy = _read_legacy()
        if legacy:
            for name, cfg in legacy.items():
                entry = dict(cfg) if isinstance(cfg, dict) else {"command": str(cfg)}
                entry.setdefault("source", "plugin")
                entry.setdefault("enabled", True)
                entry.setdefault("added_at", time.time())
                data[name] = entry
            _write(data)
    return data


def _read_legacy() -> Dict[str, Any]:
    try:
        raw = json.loads(_LEGACY_PLUGINS_FILE.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write(data: Dict[str, Dict[str, Any]]) -> None:
    MCP_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def upsert(name: str, entry: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """新增/更新一个自定义 server 条目。"""
    name = str(name or "").strip()
    if not name or "/" in name or "\\" in name:
        raise ValueError("name 不能为空且不含路径分隔符")
    if not entry.get("command") and not entry.get("url"):
        raise ValueError("command（stdio）与 url（HTTP）必须二选一")
    data = load_mcp()
    entry = dict(entry)
    entry.setdefault("source", "custom")
    entry.setdefault("enabled", True)
    entry.setdefault("added_at", time.time())
    data[name] = entry
    _write(data)
    return data


def remove(name: str) -> bool:
    data = load_mcp()
    if name in data:
        data.pop(name)
        _write(data)
        return True
    return False


def get(name: str) -> Optional[Dict[str, Any]]:
    return load_mcp().get(name)


def set_enabled(name: str, enabled: bool) -> bool:
    data = load_mcp()
    if name not in data:
        return False
    data[name]["enabled"] = bool(enabled)
    _write(data)
    return True


def build_adapter_kwargs(entry: Dict[str, Any]) -> Dict[str, Any]:
    """清单条目 → MCPToolAdapter 构造参数（不含 name，name 由 adapter_name 派生）。"""
    kw: Dict[str, Any] = {"env": dict(entry.get("env") or {})}
    if entry.get("url"):
        kw["url"] = str(entry["url"])
        if entry.get("timeout"):
            kw["timeout"] = float(entry["timeout"])
    else:
        kw["command"] = [str(entry["command"]), *[str(a) for a in entry.get("args") or []]]
    if entry.get("include_tools"):
        kw["include_tools"] = [str(t) for t in entry["include_tools"]]
    # 敏感工具标记（2026-09-11 Bug4）：自定义 MCP 的写工具默认不在硬编码
    # DEFAULT_SENSITIVE 里，default 审批模式不会挂起；连接器可在 mcp.json 声明
    # sensitive_tools 白名单，或 sensitive_all=true 整 server 强制审批。
    if entry.get("sensitive_tools"):
        kw["sensitive_tools"] = [str(t) for t in entry["sensitive_tools"]]
    if entry.get("sensitive_all"):
        kw["sensitive_all"] = True
    return kw
