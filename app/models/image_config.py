"""image_config —— 生图后端配置（单一真相源：models.json 的 purpose=="image" 条目）。"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional

from app.models.models_config import load_models, seed_defaults

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
_BACKEND_KINDS = ("openrouter", "openai_images", "comfyui")

def _entry_to_backend(m: Dict[str, Any], providers: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """把一个 purpose:image 的模型条目翻译成 image_backends.generate 可用的 backend 记录。"""
    if (m.get("purpose") or "chat") != "image":
        return None
    pid = m.get("provider") or ""
    prov = providers.get(pid) or {}
    bid = m["id"]
    if pid == "comfyui":
        return {
            "name": m.get("label") or bid,
            "backend": "comfyui",
            "base_url": prov.get("base_url") or "http://127.0.0.1:8188",
            "checkpoint": m.get("model") or "dreamshaper_8.safetensors",
        }
    api_key = (prov.get("api_key") or "").strip()
    if not api_key:
        env_key = (prov.get("env_key") or "").strip()
        if env_key:
            api_key = os.environ.get(env_key, "")
    if not api_key:
        api_key = os.environ.get(f"{pid.upper()}_API_KEY", "")
    return {
        "name": m.get("label") or bid,
        "backend": "openrouter",
        "base_url": prov.get("base_url") or "https://openrouter.ai/api/v1",
        "model": m.get("model") or "",
        "api_key": api_key,
        "env_key": prov.get("env_key") or "",
    }

def load_config() -> Dict[str, Any]:
    """读取生图后端配置（数据源 = models.json 的 purpose:image 条目）。"""
    d = load_models()
    if not (d.get("providers") or d.get("models")):
        try:
            seed_defaults(dict(os.environ))
            d = load_models()
        except Exception:  # noqa: BLE001
            pass
    providers = d.get("providers", {})
    backends: Dict[str, Any] = {}
    for m in d.get("models", []):
        rec = _entry_to_backend(m, providers)
        if rec is not None:
            backends[m["id"]] = rec
    if not backends:
        return {"backends": {}, "default": None}
    default = d.get("default_image_model")
    if default and default in backends:
        default_id = default
    else:
        default_id = None
    return {"backends": backends, "default": default_id}

def save_config(data: Dict[str, Any]) -> None:  # noqa: D401 - 保留签名以兼容极少数引用
    """兼容保留：写操作已代理到 models_config（见 upsert_backend / set_default / delete_backend）。"""
    return None

def upsert_backend(entry: Dict[str, Any]) -> Dict[str, Any]:
    """新增/更新一个生图后端（代理到 models.json 的 purpose:image 模型条目）。"""
    from app.models.models_config import (
        get_provider, upsert_model, upsert_provider,
    )
    bid = (entry.get("id") or "").strip()
    if not _ID_RE.match(bid):
        raise ValueError("后端 id 必须为非空 ASCII（字母数字/_/-，且不能以 - 开头）")
    kind = (entry.get("backend") or "openrouter").lower()
    if kind not in _BACKEND_KINDS:
        raise ValueError(f"backend 必须是 {_BACKEND_KINDS} 之一")
    if kind == "openai_images":
        kind = "openrouter"  # 别名归一化（存储层只留规范名）

    if kind == "comfyui":
        if not get_provider("comfyui"):
            upsert_provider({"id": "comfyui", "name": "本地 ComfyUI",
                             "base_url": (entry.get("base_url") or "http://127.0.0.1:8188").strip().rstrip("/"),
                             "env_key": "", "wire_api": "chat"})
        upsert_model({"id": bid, "label": (entry.get("name") or bid).strip()[:40],
                      "provider": "comfyui", "model": (entry.get("checkpoint") or "dreamshaper_8.safetensors").strip(),
                      "purpose": "image"})
    else:
        pid = "openrouter"
        if not get_provider(pid):
            upsert_provider({"id": pid, "name": (entry.get("name") or "OpenRouter 图像").strip()[:40],
                             "base_url": (entry.get("base_url") or "https://openrouter.ai/api/v1").strip().rstrip("/"),
                             "env_key": (entry.get("env_key") or "OPENROUTER_API_KEY").strip(),
                             "wire_api": "chat"})
        upsert_model({"id": bid, "label": (entry.get("name") or bid).strip()[:40],
                      "provider": pid, "model": (entry.get("model") or "google/gemini-3-pro-image").strip(),
                      "purpose": "image"})
    return load_config()

def delete_backend(bid: str) -> Dict[str, Any]:
    """删除一个生图后端（代理到 models.json：删对应 purpose:image 模型条目）。"""
    from app.models.models_config import delete_model, load_models, save_models
    delete_model(bid)
    d = load_models()
    if d.get("default_image_model") == bid:
        d["default_image_model"] = None
        save_models(d)
    return load_config()

def set_default(bid: Optional[str]) -> Dict[str, Any]:
    """设置默认生图后端（存于 models.json 的 default_image_model；None=无默认）。"""
    from app.models.models_config import load_models, save_models
    d = load_models()
    backends = load_config().get("backends", {})
    if bid and bid not in backends:
        raise ValueError(f"默认后端 '{bid}' 不存在")
    d["default_image_model"] = bid
    save_models(d)
    return load_config()
