"""models_config —— 自定义模型共享池（主 Agent 与子 Agent 共用），配置范式对齐 OpenAI Codex。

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
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

MODELS_FILE = Path(__file__).resolve().parents[1] / "models.json"

WIRE_APIS = ["chat", "responses", "anthropic"]
_PROVIDER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_/\-]*$")


def _slug(text: str) -> str:
    """把连接名转成合法 provider id：小写、空格/标点转连字符、去首尾连字符。"""
    s = (text or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    s = s.strip("-")
    return s or "conn"


def _default_data() -> Dict[str, Any]:
    return {"providers": {}, "models": [], "default_model": None}


def load_models() -> Dict[str, Any]:
    """读取 models.json（不存在/损坏则返回空结构）。"""
    if not MODELS_FILE.exists():
        return _default_data()
    try:
        d = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return _default_data()
    if not isinstance(d, dict):
        return _default_data()
    d.setdefault("providers", {})
    d.setdefault("models", [])
    d.setdefault("default_model", None)
    return d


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
    data.setdefault("providers", {})
    data.setdefault("models", [])
    data.setdefault("default_model", None)
    MODELS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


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


# ---------- 「连接」范式（对齐 Open WebUI / Cursor）：Base URL + Key + 自动发现 ----------

def discover_models(base_url: str, api_key: str = "", timeout: int = 15) -> list:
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
    headers = {"Authorization": "Bearer " + (api_key or "").strip()}
    req = _req.Request(url, headers=headers, method="GET")
    try:
        with _req.urlopen(req, timeout=timeout) as r:
            data = _json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - 发现失败不应击穿调用方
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


def upsert_connection(entry: Dict[str, Any]) -> Dict[str, Any]:
    """一次性建立/更新一个「连接」：provider + 其 chat 模型（保留 purpose:image 不破生图）。

    entry: {id, name, base_url, api_key, env_key?, wire_api?, models:[model_id,...]}
    - 建立/更新 provider（直存 api_key；wire_api 缺省时按 base_url 自动识别 anthropic）。
    - 若提供了 models 列表，则替换该 provider 下的旧 chat 模型，但保留 purpose:image 条目
      （生图通道由 ImagePane 独立管理，本连接界面不触碰）。
    - 若 models 为空，则沿用该 provider 既有 chat 模型（只更新连接名/URL/Key）。
    - 若该 provider 尚无默认模型且本次写入了 chat 模型，自动把第一个设为默认。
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
        # 移除该 provider 下的旧 chat 模型（保留 image 条目）
        data["models"] = [
            m for m in data["models"]
            if not (m.get("provider") == pid and (m.get("purpose") or "chat") != "image")
        ]
        for mid in model_ids:
            data["models"].append({
                "id": f"{pid}/{mid}",
                "label": mid,
                "provider": pid,
                "model": mid,
                "purpose": "chat",
            })
        # 自动设默认：仅当当前尚无默认时才自动设（首建连接行为）。
        # 不在保存/编辑连接时偷偷覆盖已有默认——否则任意一次保存都会把
        # 用户精心设的默认冲成刚保存 provider 的第一个模型（曾导致默认在
        # openrouter/deepseek/... 与 deepseek/deepseek-v4-flash 之间反复跳变）。
        if not data.get("default_model"):
            data["default_model"] = f"{pid}/{model_ids[0]}"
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
    """新增/更新一个自定义模型：{id,label,provider,model}。"""
    mid = (entry.get("id") or "").strip()
    if not _MODEL_ID_RE.match(mid):
        raise ValueError("模型 id 必须为非空 ASCII（字母数字/_/-，可含 /，如 openrouter/gpt-x）")
    provider = (entry.get("provider") or "").strip()
    if not provider:
        raise ValueError("provider 不能为空（必须是已存在的 provider id）")
    if not get_provider(provider):
        raise ValueError(f"provider '{provider}' 不存在，请先在「厂商」里添加")
    if not entry.get("model"):
        raise ValueError("model（模型名/slug）不能为空")
    rec = {
        "id": mid,
        "label": (entry.get("label") or mid).strip()[:40],
        "provider": provider,
        "model": entry["model"].strip(),
        # 可选参数（None 表示回退 env/适配器默认）：max_tokens 输出上限、
        # temperature 采样温度、purpose 用途标记（chat=对话 / image=生图）。
        "max_tokens": entry.get("max_tokens"),
        "temperature": entry.get("temperature"),
        "purpose": (entry.get("purpose") or "chat").strip() or "chat",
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


def set_default_model(mid: Optional[str]) -> Dict[str, Any]:
    data = load_models()
    if mid and not any(m["id"] == mid for m in data["models"]):
        raise ValueError("default_model 必须是已存在的自定义模型 id")
    data["default_model"] = mid
    save_models(data)
    return data


# ---------- 首次启动 seed（使 models.json 成为唯一真相源） ----------

def seed_defaults(env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """首次启动注入默认 providers + models，使运行时只走 register_custom_models 一条路径。

    调用前提：models.json 尚无任何 provider/models（用户未手动配置过）才注入；已配置则
    原样返回，绝不覆盖用户改动。

    - 始终注入 deepseek（默认 chat 模型；即使 key 403 也保证条目存在，注册不验 key）。
    - 按 env 凭据可见性注入 openrouter / openai / anthropic / glm / qwen。
    - 生图通道（nanobanana-pro）以 purpose:"image" 一并注入，与对话模型统一进 models.json，
      消除独立 image_config 文件带来的配置分裂。
    - anthropic provider 标 wire_api:"anthropic"，由 _adapter_for_entry 选 ClaudeAdapter
      （其端点 /v1/messages 非 OpenAI 兼容），不再靠模型名前缀猜测厂商。
    """
    env = env or dict(os.environ)
    cur = load_models()
    if cur.get("providers") or cur.get("models"):
        return cur

    providers: Dict[str, Any] = {}
    models: list = []

    # 0) ComfyUI 本地生图（本地端点，免 key；保持与历史 image_config 默认一致可用）
    providers["comfyui"] = {
        "id": "comfyui", "name": "本地 ComfyUI",
        "base_url": "http://127.0.0.1:8188", "env_key": "", "wire_api": "chat",
    }
    models.append({
        "id": "comfyui/dreamshaper-8", "label": "本地 ComfyUI (DreamShaper)",
        "provider": "comfyui", "model": "dreamshaper_8.safetensors", "purpose": "image",
    })

    # 1) DeepSeek —— 默认 chat 模型，永远存在
    providers["deepseek"] = {
        "id": "deepseek", "name": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "env_key": "DEEPSEEK_API_KEY", "wire_api": "chat",
    }
    models.append({
        "id": "deepseek-v4-flash", "label": "DeepSeek V4 Flash",
        "provider": "deepseek", "model": "deepseek-v4-flash", "purpose": "chat",
    })

    # 2) OpenRouter —— 聊天中继 + 生图通道
    if env.get("OPENROUTER_API_KEY"):
        providers["openrouter"] = {
            "id": "openrouter", "name": "OpenRouter",
            "base_url": "https://openrouter.ai/api/v1",
            "env_key": "OPENROUTER_API_KEY", "wire_api": "chat",
        }
        models.append({
            "id": "openrouter/nanobanana-pro", "label": "NanoBanana Pro (Image)",
            "provider": "openrouter", "model": "google/gemini-3-pro-image",
            "purpose": "image",
        })
        or_chat = (env.get("OPENROUTER_CHAT_MODEL") or "").strip()
        if or_chat:
            slug = or_chat.split("/")[-1]
            models.append({
                "id": f"openrouter/{slug}", "label": f"OpenRouter {or_chat}",
                "provider": "openrouter", "model": or_chat, "purpose": "chat",
            })

    # 3) OpenAI
    if env.get("OPENAI_API_KEY"):
        providers["openai"] = {
            "id": "openai", "name": "OpenAI",
            "base_url": "https://api.openai.com/v1",
            "env_key": "OPENAI_API_KEY", "wire_api": "chat",
        }
        models.append({"id": "gpt-4o-mini", "label": "GPT-4o mini",
                       "provider": "openai", "model": "gpt-4o-mini", "purpose": "chat"})
        models.append({"id": "gpt-4o", "label": "GPT-4o",
                       "provider": "openai", "model": "gpt-4o", "purpose": "chat"})

    # 4) Anthropic —— 走 ClaudeAdapter（base_url 不含 /v1，端点内部拼 /v1/messages）
    if env.get("ANTHROPIC_API_KEY"):
        providers["anthropic"] = {
            "id": "anthropic", "name": "Anthropic",
            "base_url": "https://api.anthropic.com",
            "env_key": "ANTHROPIC_API_KEY", "wire_api": "anthropic",
        }
        models.append({"id": "claude-sonnet-4-20250514", "label": "Claude Sonnet 4",
                       "provider": "anthropic", "model": "claude-sonnet-4-20250514",
                       "purpose": "chat"})

    # 5) GLM
    if env.get("GLM_API_KEY"):
        providers["glm"] = {
            "id": "glm", "name": "智谱 GLM",
            "base_url": "https://open.bigmodel.cn/api/paas/v4",
            "env_key": "GLM_API_KEY", "wire_api": "chat",
        }
        models.append({"id": "glm-4-flash", "label": "GLM-4-Flash",
                       "provider": "glm", "model": "glm-4-flash", "purpose": "chat"})
        models.append({"id": "glm-4-plus", "label": "GLM-4-Plus",
                       "provider": "glm", "model": "glm-4-plus", "purpose": "chat"})

    # 6) Qwen
    qkey = env.get("QWEN_API_KEY") or env.get("DASHSCOPE_API_KEY")
    if qkey:
        providers["qwen"] = {
            "id": "qwen", "name": "阿里 Qwen",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "env_key": "QWEN_API_KEY", "wire_api": "chat",
        }
        models.append({"id": "qwen-plus", "label": "Qwen Plus",
                       "provider": "qwen", "model": "qwen-plus", "purpose": "chat"})
        models.append({"id": "qwen-max", "label": "Qwen Max",
                       "provider": "qwen", "model": "qwen-max", "purpose": "chat"})

    # 种子数据不预设默认模型：厂商/模型目录可按凭据自动发现，但"用哪个模型"必须由
    # 用户在配置里明确选择，不替用户偷偷定一个内置模型。
    data = {"providers": providers, "models": models, "default_model": None}
    save_models(data)
    return data
