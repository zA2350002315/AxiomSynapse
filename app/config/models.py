"""app/config/models.py —— 自定义模型共享池（主 Agent 与子 Agent 共用），配置范式对齐 OpenAI Codex。

本模块由原 ``app/models_config.py`` 迁移而来，行为与默认值完全不变。

Codex 风格：模型就是一个字符串（provider/model-id），provider 是头等概念——
每个 provider 含 base_url + api_key（UI 直存，单操作员部署范式）+ 可选的 env_key（环境变量名回退）
+ wire_api（chat/responses/anthropic）。没有 vendor 枚举、没有 kind（生图/文字）区分。

「连接」范式（对齐 Open WebUI / Cursor）：用户在前端填 Base URL + API Key 即完成一次连接，
连上后调 /v1/models 自动发现模型列表，无需手填底层 model 串。api_key 直存 models.json
（与主流单操作员本地部署一致），env_key 仅作运行时回退层（保留以兼容 .env 注入的既有 key）。

    {
      "providers": {
        "openrouter": {"name":"OpenRouter","base_url":"https://openrouter.ai/api/v1",
                       "env_key":"OPENROUTER_API_KEY","wire_api":"chat"}
      },
      "models": [
        {"id":"openrouter/deepseek-v4-flash","label":"DeepSeek V4 Flash",
         "provider":"openrouter","model":"deepseek-v4-flash"}
      ],
      "default_model": "deepseek-v4-flash"
    }

设计要点：
- 单一 models.json 作为唯一配置源；主引擎与子 Agent 进程都读它，保证两边一致。
- api_key 直存：连接范式下 UI 直接粘贴 key 落入 models.json（单操作员部署范式，与主流前端一致）；
  运行时优先用直存 api_key，回退 env[env_key]（保留 .env 注入兼容）。
- 不区分「生图模型 / 文字模型」：模型就是模型。生图由子 Agent 负责——子 Agent 用
  自己分配的模型生图（provider 走 /images 端点），普通聊天模型则自动落到默认 OpenRouter
  图像通道；主 Agent 只管对话，不注册生图工具。
"""
from __future__ import annotations

import json
import copy
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional

from app.security.crypto import encrypt_value, decrypt_value

from ._signal import notify_config_change

# 本文件位于 <root>/app/config/models.py，上溯两级即项目根
MODELS_FILE = Path(__file__).resolve().parents[2] / "models.json"

WIRE_APIS = ["chat", "responses", "anthropic"]
_PROVIDER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./\-]*$")  # 允许 .：真实模型名常带点（gpt-4.1/qwen2.5）

# 2026-09-22 性能优化：load_models() mtime 缓存——文件未变则直接返回缓存，
# 避免每节点 2 次同步磁盘读 + JSON 解析。save_models() 写入后 mtime 自然变化，
# 下一次读取自动失效重建。
_models_cache: Dict[str, Any] = {"mtime": None, "data": None}


def _slug(text: str) -> str:
    """把连接名转成合法 provider id：小写、空格/标点转连字符、去首尾连字符。"""
    s = (text or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    s = s.strip("-")
    return s or "conn"


def _default_data() -> Dict[str, Any]:
    return {"providers": {}, "models": [], "default_model": None, "service_keys": {}}


def load_models() -> Dict[str, Any]:
    """读取 models.json（不存在/损坏则返回空结构）。

    加载时自动解密 provider 的 api_key 字段。

    2026-09-22 性能优化：按文件 mtime 缓存——文件未变则直接返回缓存，
    避免每节点多次同步磁盘读 + JSON 解析。
    """
    global _models_cache
    try:
        cur_mtime = MODELS_FILE.stat().st_mtime if MODELS_FILE.exists() else None
    except OSError:
        cur_mtime = None
    if cur_mtime is not None and cur_mtime == _models_cache["mtime"] and _models_cache["data"] is not None:
        return copy.deepcopy(_models_cache["data"])
    if not MODELS_FILE.exists():
        _models_cache = {"mtime": cur_mtime, "data": _default_data()}
        return _default_data()
    try:
        d = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        _models_cache = {"mtime": cur_mtime, "data": _default_data()}
        return _default_data()
    if not isinstance(d, dict):
        _models_cache = {"mtime": cur_mtime, "data": _default_data()}
        return _default_data()
    d.setdefault("providers", {})
    d.setdefault("models", [])
    d.setdefault("default_model", None)
    d.setdefault("service_keys", {})

    # 解密所有 provider 的 api_key
    for pid, provider in d.get("providers", {}).items():
        if provider.get("api_key"):
            provider["api_key"] = decrypt_value(provider["api_key"])

    # 解密 service_keys
    for sk_name, sk_val in d.get("service_keys", {}).items():
        if sk_val:
            d["service_keys"][sk_name] = decrypt_value(sk_val)

    _models_cache = {"mtime": cur_mtime, "data": d}
    return copy.deepcopy(d)


def model_for_tier(tier: str) -> Optional[str]:
    """tier 档位 → 模型 id（程序节点 tier 声明的消费端）。

    解析顺序：环境变量 ``SA_TIER_<TIER>``（如 SA_TIER_CHEAP / SA_TIER_STRONG）优先；
    其次 models.json 显式 ``tiers`` 表；再回退 purpose==tier 扫描；全空返回 None
    （调用方维持线程当前模型）。解析结果/失败都会由调用方打日志——禁止静默回落。"""
    t = (tier or "").strip().lower()
    if not t:
        return None
    env = os.environ.get(f"SA_TIER_{t.upper()}", "").strip()
    if env:
        return env
    try:
        data = load_models()
        tiers = data.get("tiers") or {}
        if isinstance(tiers, dict) and tiers.get(t):
            return str(tiers[t])
        for m in data.get("models", []) or []:
            if (m.get("purpose") or "").strip().lower() == t and m.get("id"):
                return str(m["id"])
    except Exception:  # noqa: BLE001 - 配置损坏不影响主流程（回退线程当前模型）
        pass
    return None


def configured_default_model() -> str:
    """配置里的默认模型（models.json 的 ``default_model``）——默认模型的唯一来源。

    刻意**不设任何硬编码兜底**：未配置即返回 ""，由调用方决定是报错还是要求显式
    指定模型。这样"改了配置却仍静默走内置模型"的双真源问题就不会再出现。
    """
    return load_models().get("default_model") or ""


def configured_default_base_url() -> str:
    """默认模型所属 provider 的 ``base_url``——同样来自 models.json，无硬编码。

    用于启动横幅展示；默认模型未配置或找不到对应 provider 时返回 ""。
    """
    model = configured_default_model()
    if not model:
        return ""
    data = load_models()
    entry = next((m for m in data.get("models", []) if m.get("id") == model), None)
    if entry is None:
        return ""
    provider = (data.get("providers") or {}).get(entry.get("provider")) or {}
    return provider.get("base_url") or ""


def save_models(data: Dict[str, Any]) -> None:
    global _models_cache
    data = copy.deepcopy(data)
    data.setdefault("providers", {})
    data.setdefault("models", [])
    data.setdefault("default_model", None)

    # 保存前加密所有 provider 的 api_key
    for pid, provider in data.get("providers", {}).items():
        if provider.get("api_key"):
            provider["api_key"] = encrypt_value(provider["api_key"])

    # 加密 service_keys
    data.setdefault("service_keys", {})
    for sk_name, sk_val in data.get("service_keys", {}).items():
        if sk_val:
            data["service_keys"][sk_name] = encrypt_value(sk_val)

    tmp = MODELS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, MODELS_FILE)
    _models_cache = {"mtime": None, "data": None}  # 失效缓存，下次读取重新加载
    # 广播配置变更事件（供上层失效各自的派生缓存）
    notify_config_change("models")


# ---------- providers（Codex 风格：端点 + 环境变量名，不存 key） ----------

def upsert_provider(entry: Dict[str, Any]) -> Dict[str, Any]:
    """新增/更新一个 provider 块：{id,name,base_url,env_key,api_key,wire_api}。

    api_key 直存（连接范式，单操作员部署）；env_key 保留作运行时回退层。
    """
    pid = (entry.get("id") or "").strip()
    if not _PROVIDER_ID_RE.match(pid):
        raise ValueError("provider id 必须为非空 ASCII（字母数字/_/-，且不能以 - 开头）")
    if not (entry.get("base_url") or "").strip():
        raise ValueError("base_url 不能为空（OpenAI 兼容端点，通常含 /v1）")
    rec = {
        "id": pid,
        "name": (entry.get("name") or pid).strip()[:40],
        "base_url": entry["base_url"].strip().rstrip("/"),
        "env_key": (entry.get("env_key") or "").strip(),
        "api_key": (entry.get("api_key") or "").strip(),
        # wire_api: chat=OpenAI 兼容 chat completions；responses=Responses API（兼容层同走）；
        # anthropic=ClaudeAdapter（端点 /v1/messages）
        "wire_api": entry.get("wire_api") if entry.get("wire_api") in WIRE_APIS else "chat",
    }
    data = load_models()
    data["providers"][pid] = rec
    save_models(data)
    return data


def delete_provider(pid: str) -> Dict[str, Any]:
    """删除 provider，并级联删除引用了它的模型（含生图条目）。"""
    data = load_models()
    data["providers"].pop(pid, None)
    data["models"] = [m for m in data["models"] if m.get("provider") != pid]
    save_models(data)
    return data


def get_provider(pid: str) -> Optional[Dict[str, Any]]:
    return load_models()["providers"].get(pid)


def resolve_key(provider_id: str, env: Dict[str, str]) -> str:
    """取 provider 的 api_key：优先直存 api_key，回退 env[env_key]。"""
    p = get_provider(provider_id)
    if not p:
        return ""
    if p.get("api_key"):
        return p["api_key"]
    if p.get("env_key"):
        return env.get(p["env_key"], "") or ""
    return ""


# ---------- 第三方服务 key（Tavily / Context7 等，非 LLM provider） ----------

# 已知的第三方服务定义（前端配置 UI 用）
SERVICE_KEY_DEFS = [
    {"id": "tavily", "label": "Tavily 搜索", "env_key": "TAVILY_API_KEY", "desc": "联网搜索 API（tavily.com）"},
]


def get_service_key(name: str) -> str:
    """取第三方服务 key：优先 models.json 配置，回退环境变量。"""
    import os as _os
    data = load_models()
    val = (data.get("service_keys") or {}).get(name, "")
    if val:
        return val
    # 回退环境变量
    for d in SERVICE_KEY_DEFS:
        if d["id"] == name and d.get("env_key"):
            return _os.environ.get(d["env_key"], "")
    return ""


def set_service_key(name: str, key: str) -> Dict[str, Any]:
    """设置第三方服务 key（空串=清除）。"""
    data = load_models()
    data.setdefault("service_keys", {})
    if key:
        data["service_keys"][name] = key
    else:
        data["service_keys"].pop(name, None)
    save_models(data)
    return data.get("service_keys", {})


def list_service_keys() -> Dict[str, str]:
    """列出所有已配置的第三方服务 key（脱敏：只返回是否已配置）。"""
    data = load_models()
    return {k: ("***" if v else "") for k, v in (data.get("service_keys") or {}).items()}


# ---------- 「连接」范式（对齐 Open WebUI / Cursor）：Base URL + Key + 自动发现 ----------

def _connection_key(base: str, api_key: str) -> str:
    key = (api_key or "").strip()
    if key:
        return key
    for provider in (load_models().get("providers") or {}).values():
        if (provider.get("base_url") or "").rstrip("/") == base:
            key = provider.get("api_key") or os.environ.get(provider.get("env_key") or "", "")
            if key:
                return key
    return ""


def discover_models(base_url: str, api_key: str = "", timeout: int = 15, *, strict: bool = False) -> list:
    """调 /v1/models 自动发现模型 id 列表；超时/异常/不支持时返回空列表（不抛错）。

    用于「连接」界面「拉取模型列表」按钮：连上后自动列出可用模型，用户勾选启用，
    免去手填底层 model 串。OpenAI 兼容响应：{"object":"list","data":[{"id":...}]}。
    """
    import json as _json
    import urllib.error as _err
    import urllib.request as _req

    base = (base_url or "").strip().rstrip("/")
    if not base:
        return []
    url = base + "/models"
    headers = {"Authorization": "Bearer " + _connection_key(base, api_key)}
    req = _req.Request(url, headers=headers, method="GET")
    try:
        with _req.urlopen(req, timeout=timeout) as r:
            data = _json.loads(r.read().decode("utf-8"))
    except _err.HTTPError as exc:
        if strict:
            from urllib.parse import urlsplit
            endpoint = urlsplit(base)
            if exc.code == 404 and endpoint.hostname == "ark.cn-beijing.volces.com" and endpoint.path.rstrip("/") == "/api/plan/v3":
                raise ValueError("方舟 Plan 的 /models 接口不支持自动发现。请手动填写套餐支持的模型 ID，例如 doubao-seed-2.1-pro 或 glm-5.3-flash；保存时会实际验证。") from None
            if exc.code in (401, 403):
                raise ValueError("拉取模型列表被拒绝，请检查 API Key、接口地址和账号权限。") from None
            raise ValueError(f"模型列表接口返回 HTTP {exc.code}；该服务可能不支持自动发现，请手动填写模型 ID。") from None
        return []
    except Exception:  # noqa: BLE001
        if strict:
            raise ValueError("无法获取模型列表，请检查网络、代理和接口地址，或手动填写模型 ID。") from None
        return []
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    ids: list = []
    for it in items:
        mid = it.get("id") if isinstance(it, dict) else None
        if isinstance(mid, str) and mid not in ids:
            ids.append(mid)
    return ids


def test_connection(base_url: str, api_key: str = "", model: str = "",
                    wire_api: str = "chat", timeout: int = 15) -> Dict[str, Any]:
    """保存连接/模型前的最小 chat 实测（fail-closed，2026-09-05 借鉴 OpenClaw 引导流程）。

    对 OpenAI 兼容 / Responses / Anthropic 端点发一轮最小 chat（"ping"，max_tokens=1），
    只有真实对话回路通才算可用——**/v1/models 能拉列表 ≠ 能 chat**：key 可能缺 chat 权限、
    模型名可能错、plan/专用端点可能拒绝标准路径（方舟 plan/v3 用标准 /api/v3 即 401）。
    任何异常返回 ``{"ok": False, "error": ...}`` 不抛错；成功返回
    ``{"ok": True, "model": m, "latency_ms": n}``。

    - ``model`` 为空 → 退化为 discover_models（仅验端点 + key，验不了具体模型）；
    - ``api_key`` 为空 → 按 base_url 匹配已存 provider 补 key（编辑/留空复用场景）。
    """
    import time as _t
    import urllib.error as _err
    import urllib.request as _req

    base = (base_url or "").strip().rstrip("/")
    if not base:
        return {"ok": False, "error": "base_url 为空"}
    key = _connection_key(base, api_key)
    m = (model or "").strip()
    if not m:
        # 无具体模型：退化为端点/凭据验证（能拉 /models 即认为连通）
        found = discover_models(base, key, timeout=timeout)
        return {"ok": bool(found), "model": None,
                "error": None if found else "端点无响应或无 /models 列表（可先「拉取模型列表」定位）"}

    wire = wire_api if wire_api in WIRE_APIS else "chat"
    if wire == "anthropic":
        url = base + "/messages"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01",
                   "content-type": "application/json"}
        payload = {"model": m, "max_tokens": 64,
                   "messages": [{"role": "user", "content": "ping"}]}
    elif wire == "responses":
        url = base + "/responses"
        headers = {"Authorization": "Bearer " + key, "content-type": "application/json"}
        payload = {"model": m, "input": "ping", "max_output_tokens": 64}
    else:  # chat
        url = base + "/chat/completions"
        headers = {"Authorization": "Bearer " + key, "content-type": "application/json"}
        payload = {"model": m, "messages": [{"role": "user", "content": "ping"}],
                   "max_tokens": 64}

    def _err_detail(exc) -> str:
        """HTTPError 优先读响应体里的 error.message/error/message；其余取原因。"""
        if isinstance(exc, _err.HTTPError):
            try:
                import json as _json
                b = _json.loads(exc.read().decode("utf-8", "replace"))
                em = b.get("error") if isinstance(b, dict) else None
                if isinstance(em, dict):
                    msg = em.get("message") or em.get("msg") or ""
                else:
                    msg = em if isinstance(em, str) else ""
                detail = str(msg)[:160] if msg else str(b)[:160]
                if detail.strip():
                    return f"HTTP {exc.code}: {detail}"
            except Exception:  # noqa: BLE001 - 非 JSON 响应体退回状态码
                pass
            return f"HTTP {exc.code}"
        return str(getattr(exc, "reason", exc))[:160]

    t0 = _t.monotonic()
    try:
        def request():
            req = _req.Request(url, data=json.dumps(payload).encode("utf-8"),
                               headers=headers, method="POST")
            with _req.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
            if not isinstance(data, dict) or data.get("error"):
                raise ValueError("服务返回无效的模型响应")
            if wire == "chat":
                choices = data.get("choices") or []
                message = choices[0].get("message", {}) if choices and isinstance(choices[0], dict) else {}
                content = message.get("content") if isinstance(message, dict) else None
                valid = (bool(content.strip()) if isinstance(content, str) else
                         any(isinstance(part, dict) and bool(str(part.get("text") or "").strip()) for part in content)
                         if isinstance(content, list) else False)
                calls = message.get("tool_calls") if isinstance(message, dict) else []
                valid = valid or (isinstance(calls, list) and any(
                    isinstance(call, dict) and call.get("id") and isinstance(call.get("function"), dict)
                    and call["function"].get("name") for call in calls))
            else:
                if wire == "responses":
                    items = data.get("output") or []
                    if data.get("status") not in ("completed", None):
                        raise ValueError("模型响应尚未完成")
                    parts = [part for item in items if isinstance(item, dict) for part in (item.get("content") or [])]
                    valid = any(isinstance(item, dict) and item.get("type") == "function_call"
                                and item.get("call_id") and item.get("name") for item in items)
                else:
                    parts = data.get("content") or []
                    valid = False
                valid = valid or any(isinstance(part, dict) and ((part.get("type") in ("text", "output_text") and bool(str(part.get("text") or "").strip())) or (part.get("type") == "tool_use" and part.get("id") and part.get("name"))) for part in parts)
            if not valid:
                raise ValueError("服务未返回有效的模型内容，请检查接口类型和模型配置")
        try:
            request()
        except _err.HTTPError as exc:
            from synapse_agent.llm import _requires_completion_tokens
            detail = _err_detail(exc)
            if wire != "chat" or exc.code != 400 or not _requires_completion_tokens(detail):
                raise ValueError(detail) from exc
            payload["max_completion_tokens"] = payload.pop("max_tokens")
            request()
    except Exception as exc:  # noqa: BLE001 - fail-closed：任何失败都如实回传
        return {"ok": False, "model": m, "latency_ms": int((_t.monotonic() - t0) * 1000),
                "error": f"{_err_detail(exc)}（模型 {m}）"}
    return {"ok": True, "model": m, "latency_ms": int((_t.monotonic() - t0) * 1000)}


def upsert_connection(entry: Dict[str, Any]) -> Dict[str, Any]:
    """一次性建立/更新一个「连接」：provider + 其 chat 模型（保留 purpose:image 不破生图）。

    entry: {id, name, base_url, api_key, env_key?, wire_api?, models:[model_id,...]}
    - 建立/更新 provider（直存 api_key；wire_api 缺省时按 base_url 自动识别 anthropic）。
    - 若提供了 models 列表，则替换该 provider 下的旧 chat 模型，但保留 purpose:image 条目
      （生图通道由 ImagePane 独立管理，本连接界面不触碰）。
    - 若 models 为空，则沿用该 provider 既有 chat 模型（只更新连接名/URL/Key）。
    - 默认模型由用户显式选择；保存连接不自动选择模型。
    """
    # id 缺省时由 name 自动 slug（防御前端漏传；与前端 slug() 行为一致）
    pid = (entry.get("id") or "").strip()
    if not pid:
        name = (entry.get("name") or "").strip()
        if not name:
            raise ValueError("连接 id 与 name 不能同时为空")
        pid = _slug(name)
    if not (entry.get("base_url") or "").strip():
        raise ValueError("base_url 不能为空（OpenAI 兼容端点，通常含 /v1）")
    # wire_api 自动识别：anthropic 端点走 ClaudeAdapter，其余走 OpenAI 兼容
    wire = entry.get("wire_api")
    if not wire:
        base = entry["base_url"]
        wire = "anthropic" if "anthropic.com" in base else "chat"

    # 编辑时若未提供 key，保留既有 provider 的 key（避免误清空）
    existing = get_provider(pid)
    api_key = entry.get("api_key") or ""
    env_key = entry.get("env_key") or ""
    if existing:
        if not api_key:
            api_key = existing.get("api_key") or ""
        if not env_key:
            env_key = existing.get("env_key") or ""

    upsert_provider({
        "id": pid,
        "name": entry.get("name") or pid,
        "base_url": entry["base_url"],
        "api_key": api_key,
        "env_key": env_key,
        "wire_api": wire,
    })

    model_ids = [m.strip() for m in (entry.get("models") or []) if m and m.strip()]
    data = load_models()
    if model_ids:
        previous = {m["model"]: m for m in data["models"] if m.get("provider") == pid}
        # 移除该 provider 下的旧 chat 模型（保留 image 条目）
        data["models"] = [
            m for m in data["models"]
            if not (m.get("provider") == pid and (m.get("purpose") or "chat") != "image")
        ]
        for mid in model_ids:
            data["models"].append({
                **previous.get(mid, {}),
                "id": previous.get(mid, {}).get("id") or f"{pid}/{mid}",
                "label": previous.get(mid, {}).get("label") or mid,
                "provider": pid,
                "model": mid,
                "purpose": "chat",
            })
        if data.get("default_model") and not any(m["id"] == data["default_model"] for m in data["models"]):
            data["default_model"] = None
    save_models(data)
    return data


def delete_connection(pid: str) -> Dict[str, Any]:
    """删除一个「连接」：移除其 chat 模型；若 provider 仍被生图条目引用则保留 provider。

    与 delete_provider（级联删除全部，含生图）不同，本函数只删 chat 模型，避免误删
    ImagePane 管理的生图后端。仅当 provider 下无任何 image 模型时才彻底移除 provider 块。
    """
    data = load_models()
    has_image = any(
        m.get("provider") == pid and (m.get("purpose") or "chat") == "image"
        for m in data["models"]
    )
    if not has_image:
        data["providers"].pop(pid, None)
    data["models"] = [
        m for m in data["models"]
        if not (m.get("provider") == pid and (m.get("purpose") or "chat") != "image")
    ]
    if data.get("default_model") and not any(
        m["id"] == data["default_model"] for m in data["models"]
    ):
        data["default_model"] = None
    save_models(data)
    return data


# ---------- models（provider/model-id 形式，无 vendor/kind） ----------

def upsert_model(entry: Dict[str, Any]) -> Dict[str, Any]:
    """新增/更新一个自定义模型：{id,label,provider,model}。

    2026-09-02 WorkBuddy 化（快速添加单模型）：provider 可留空，改由
    ``base_url`` + ``api_key``（可选 ``wire_api``）自包含接入——后端按 URL
    host 自动生成/复用 provider 块（同 host 幂等），用户视角只需三字段：
    URL / Key / 模型名。显式传 provider 时行为与旧版完全一致。
    """
    mid = (entry.get("id") or "").strip()
    if not _MODEL_ID_RE.match(mid):
        raise ValueError("模型 id 必须为非空 ASCII（字母数字/_/-，可含 /，如 openrouter/gpt-x）")
    existing_model = get_model(mid) or {}
    entry = {**existing_model, **entry}
    window = entry.get("context_window")
    if window is not None and (type(window) is not int or window <= 0):
        raise ValueError("context_window 必须是正整数，留空自动识别模型窗口")
    ratio = entry.get("context_ratio")
    if ratio is not None and (type(ratio) not in (int, float) or not 0 < ratio <= 1):
        raise ValueError("context_ratio 必须大于 0 且不超过 1")
    provider = (entry.get("provider") or "").strip()
    base_url = (entry.get("base_url") or "").strip().rstrip("/")
    api_key = (entry.get("api_key") or "").strip()

    if not provider:
        # WorkBuddy 式自包含接入：优先按 base_url 归入现有 provider（同端点的模型
        # 自动归到同一连接，避免方舟等同 URL 重复建卡片）；无匹配才按 host 新建
        if not base_url:
            raise ValueError("provider 留空时必须提供 base_url（自包含接入）")
        _norm = (lambda u: u.rstrip("/"))
        existing_by_url = next(
            (pid for pid, pb in load_models().get("providers", {}).items()
             if _norm(pb.get("base_url") or "") == _norm(base_url)),
            None,
        )
        if existing_by_url:
            existing = get_provider(existing_by_url) or {}
            if ((api_key and api_key != _connection_key(base_url, ""))
                    or (entry.get("wire_api") and entry["wire_api"] != (existing.get("wire_api") or "chat"))):
                raise ValueError("该地址已有连接，请先在连接管理中修改密钥或接口类型")
            provider = existing_by_url
    if not provider:
        host = re.sub(r"^https?://", "", base_url).split("/")[0]
        provider = _slug(host)
        if not _PROVIDER_ID_RE.match(provider):
            provider = "custom-" + provider if provider else "custom"
        existing = get_provider(provider)
        if existing and (existing.get("base_url") or "").rstrip("/") != base_url:
            raise ValueError("该域名已有不同地址的连接，请使用连接管理添加新连接")
        if existing is None:
            upsert_provider({
                "id": provider,
                "name": host,
                "base_url": base_url,
                "api_key": api_key,
                "env_key": (entry.get("env_key") or "").strip(),
                "wire_api": entry.get("wire_api") or "chat",
            })
        elif api_key:
            # 同 host 已有连接：仅当本次提供了 key 且原 provider 无直存 key 时补上
            if not existing.get("api_key"):
                upsert_provider({**existing, "api_key": api_key})
    if not provider:
        raise ValueError("provider 不能为空（必须是已存在的 provider id）")
    if not get_provider(provider):
        raise ValueError(f"provider '{provider}' 不存在，请先在「厂商」里添加")
    if not entry.get("model"):
        raise ValueError("model（模型名/slug）不能为空")
    rec = {
        **existing_model,
        "id": mid,
        "label": (entry.get("label") or mid).strip()[:40],
        "provider": provider,
        "model": entry["model"].strip(),
        # 可选参数（None 表示回退 env/适配器默认）：max_tokens 输出上限、
        # temperature 采样温度、purpose 用途标记（chat=对话 / image=生图）。
        "max_tokens": entry.get("max_tokens"),
        "temperature": entry.get("temperature"),
        "purpose": (entry.get("purpose") or "chat").strip() or "chat",
        # reasoning: 显式声明推理模型（True/False/None）。None 回退 llm.py 子串启发式。
        "reasoning": entry.get("reasoning"),
        "context_window": window,
        "context_ratio": ratio,
    }
    data = load_models()
    models = data["models"]
    idx = next((i for i, m in enumerate(models) if m["id"] == mid), None)
    if idx is None:
        models.append(rec)
    else:
        models[idx] = rec
    save_models(data)
    return data


def delete_model(mid: str) -> Dict[str, Any]:
    data = load_models()
    data["models"] = [m for m in data["models"] if m["id"] != mid]
    if data.get("default_model") == mid:
        data["default_model"] = None
    save_models(data)
    return data


def get_model(mid: str) -> Optional[Dict[str, Any]]:
    """按 id 取自定义模型条目（生图解析 / worker 模型绑定用）；不存在返回 None。"""
    data = load_models()
    return next((m for m in data["models"] if m["id"] == mid), None)


@lru_cache(maxsize=256)
def _catalog_context_window(model: str) -> Optional[int]:
    from synapse_agent.llm import _litellm_mod
    import contextlib
    import io
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            info = _litellm_mod().get_model_info(model)
        value = info.get("max_input_tokens")
        return value if type(value) is int and value > 0 else None
    except Exception:  # noqa: BLE001 - 自定义端点可能不在模型目录中
        return None


def model_context_window(mid: str, *, use_override: bool = True) -> Optional[int]:
    data = load_models()
    entry = next((m for m in data.get("models", []) if m.get("id") == mid), {})
    provider = data.get("providers", {}).get(entry.get("provider"), {})
    window = entry.get("context_window")
    if provider.get("type") == "local":
        actual = provider.get("context_window")
        if type(actual) is not int or actual <= 0:
            actual = 32768
        if use_override and type(window) is int and window > 0:
            return min(window, actual)
        return actual
    if use_override and type(window) is int and window > 0:
        return window
    model = entry.get("model") or mid
    # 方舟 Plan 的模型别名不在 LiteLLM 表中，额度来源：
    # https://docs.volcengine.com/docs/ark/agent-plan-personal-opencode?lang=en
    from urllib.parse import urlsplit
    endpoint = urlsplit(provider.get("base_url") or "")
    if (endpoint.hostname == "ark.cn-beijing.volces.com"
            and endpoint.path.rstrip("/") in ("/api/plan/v3", "/api/plan", "/api/coding/v3", "/api/coding")
            and model.lower() == "doubao-seed-2.1-pro"):
        return 1024000
    return _catalog_context_window(model) if model else None


def set_default_model(mid: Optional[str]) -> Dict[str, Any]:
    data = load_models()
    if mid and not any(m["id"] == mid for m in data["models"]):
        raise ValueError("default_model 必须是已存在的自定义模型 id")
    data["default_model"] = mid
    save_models(data)
    return data


# ---------- 首次启动 seed（使 models.json 成为唯一真相源） ----------

def seed_defaults(env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """首次启动注入默认 providers + models（2026-09-02 WorkBuddy 化瘦身版）。

    原则：**每个厂商只给 2~3 个当前最强模型**，不做大而全的目录——用户要更多
    就走「＋ 新增自定义模型」（URL + Key + 模型名，三字段自包含接入）。

    调用前提：models.json 尚无任何 provider/models 时才注入；已配置则原样返回。
    凭据可见性决定注入哪些厂商；deepseek 始终注入（保证默认条目存在）。
    """
    env = env or dict(os.environ)
    cur = load_models()
    if cur.get("providers") or cur.get("models"):
        return cur

    providers: Dict[str, Any] = {}
    models: list = []

    def add_provider(pid: str, name: str, base_url: str, env_key: str = "",
                     wire_api: str = "chat") -> None:
        providers[pid] = {"id": pid, "name": name, "base_url": base_url,
                          "env_key": env_key, "wire_api": wire_api}

    def add_model(mid: str, label: str, pid: str, model: str,
                  purpose: str = "chat", reasoning: Optional[bool] = None) -> None:
        entry: Dict[str, Any] = {"id": mid, "label": label, "provider": pid,
                                  "model": model, "purpose": purpose}
        if reasoning is not None:
            entry["reasoning"] = reasoning
        models.append(entry)

    # 0) ComfyUI 本地生图（本地端点，免 key）
    add_provider("comfyui", "本地 ComfyUI", "http://127.0.0.1:8188")
    add_model("comfyui/dreamshaper-8", "本地 ComfyUI (DreamShaper)",
              "comfyui", "dreamshaper_8.safetensors", "image")

    # 1) DeepSeek —— 默认 chat 模型，永远存在（2 个）
    add_provider("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY")
    add_model("deepseek-v4-flash", "DeepSeek V4 Flash", "deepseek", "deepseek-v4-flash")
    add_model("deepseek-reasoner", "DeepSeek Reasoner", "deepseek", "deepseek-reasoner", reasoning=True)

    # 2) OpenRouter —— 中继（image 生图 + free chat 通道，2 个）
    if env.get("OPENROUTER_API_KEY"):
        add_provider("openrouter", "OpenRouter", "https://openrouter.ai/api/v1",
                     "OPENROUTER_API_KEY")
        add_model("openrouter/nanobanana-pro", "NanoBanana Pro (Image)",
                  "openrouter", "google/gemini-3-pro-image", "image")
        add_model("openrouter/nemotron-3.5-lightning-free",
                  "Nemotron 3.5 Lightning (free)", "openrouter",
                  "nvidia/nemotron-3.5-lightning:free")

    # 3) 火山方舟 Agent Plan（3 个）
    if env.get("ARK_API_KEY"):
        add_provider("ark", "火山方舟 Agent Plan",
                     "https://ark.cn-beijing.volces.com/api/plan/v3", "ARK_API_KEY")
        add_model("ark/ark-code-latest", "方舟代码路由（最新）", "ark", "ark-code-latest")
        add_model("ark/doubao-seed-2.0-pro", "Doubao Seed 2.0 Pro", "ark",
                  "doubao-seed-2.0-pro")
        add_model("ark/kimi-k2.6", "Kimi K2.6", "ark", "kimi-k2.6")
        add_model("ark/glm-5.3-flash", "GLM 5.3 Flash", "ark", "glm-5.3-flash")

    # 4) OpenAI（2 个）
    if env.get("OPENAI_API_KEY"):
        add_provider("openai", "OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY")
        add_model("openai/gpt-5.1", "GPT-5.1", "openai", "gpt-5.1")
        add_model("openai/gpt-5.1-mini", "GPT-5.1 mini", "openai", "gpt-5.1-mini")

    # 5) Anthropic（2 个）
    if env.get("ANTHROPIC_API_KEY"):
        add_provider("anthropic", "Anthropic", "https://api.anthropic.com/v1",
                     "ANTHROPIC_API_KEY", "anthropic")
        add_model("anthropic/claude-opus-5", "Claude Opus 5", "anthropic", "claude-opus-5")
        add_model("anthropic/claude-sonnet-5", "Claude Sonnet 5", "anthropic",
                  "claude-sonnet-5")

    # 6) Google（2 个）
    if env.get("GOOGLE_API_KEY") or env.get("GEMINI_API_KEY"):
        add_provider("google", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta",
                     "GEMINI_API_KEY")
        add_model("google/gemini-3.5-flash", "Gemini 3.5 Flash", "google",
                  "gemini-3.5-flash")
        add_model("google/gemini-2.5-pro", "Gemini 2.5 Pro", "google", "gemini-2.5-pro")

    # 7) Qwen（2 个）
    if env.get("QWEN_API_KEY") or env.get("DASHSCOPE_API_KEY"):
        add_provider("qwen", "通义千问", "https://dashscope.aliyuncs.com/compatible-mode/v1",
                     "QWEN_API_KEY")
        add_model("qwen/qwen3.8-max", "Qwen3.8 Max", "qwen", "qwen3.8-max")
        add_model("qwen/qwen3.8-flash", "Qwen3.8 Flash", "qwen", "qwen3.8-flash")

    # 8) 智谱（2 个）
    if env.get("ZHIPU_API_KEY") or env.get("GLM_API_KEY"):
        add_provider("zhipu", "智谱 GLM", "https://open.bigmodel.cn/api/paas/v4",
                     "ZHIPU_API_KEY")
        add_model("zhipu/glm-5.2", "GLM-5.2", "zhipu", "glm-5.2")
        add_model("zhipu/glm-4.7", "GLM-4.7", "zhipu", "glm-4.7")

    # 9) Moonshot（2 个）
    if env.get("MOONSHOT_API_KEY"):
        add_provider("moonshot", "Moonshot Kimi", "https://api.moonshot.cn/v1",
                     "MOONSHOT_API_KEY")
        add_model("moonshot/kimi-k3", "Kimi K3", "moonshot", "kimi-k3")
        add_model("moonshot/kimi-k2.7-code", "Kimi K2.7 Code", "moonshot", "kimi-k2.7-code")

    data = {"providers": providers, "models": models, "default_model": None}
    save_models(data)
    return data
