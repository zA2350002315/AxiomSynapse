"""image_config —— 生图后端配置（单一真相源：models.json 的 purpose=="image" 条目）。

本模块是 models.json 生图通道的「轻量适配层」，取代历史上的 image_config.json：
- 读取：扫描 models.json 中 purpose=="image" 的模型条目，翻译成 image_backends.generate
  所需的 backend 记录（openrouter/openai_images 类走通用 OpenAI Images 兼容 /images 端点；
  comfyui 走本地 txt2img 工作流）。
- 写入：/api/image-config 的增删改经本模块代理到 models_config（upsert_model / delete_model /
  default_image_model），不再有独立 image_config.json 文件，消除配置分裂。

api_key 优先直存（连接范式），回退 provider.env_key 从环境变量读取。
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional

from app.models_config import load_models, seed_defaults

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
# backend 种类："openrouter" = 通用 OpenAI Images 兼容 /images 通道（任意 provider
# base_url，不只限 OpenRouter；"openai_images" 是同义别名，写入时归一化）；"comfyui" = 本地 ComfyUI。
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
    # 默认：openrouter 类 /images 端点（provider 提供 base_url + api_key/env_key）
    # key 解析对齐 chat 通道（llm_registry._adapter_for_entry）：直存 api_key →
    # env[env_key] → <PID>_API_KEY 约定名（如 OPENROUTER_API_KEY，来自 .env）。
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
    """读取生图后端配置（数据源 = models.json 的 purpose:image 条目）。

    若 models.json 尚未 seed（独立子进程在引擎 seed 之前被拉起的边界场景），先尝试
    seed_defaults 再读，保证生图通道自愈；seed 仅在 models.json 为空时注入，不覆盖既有配置。
    """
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
        # 刻意不设硬编码兜底：未显式配置 default_image_model 即视为「无默认」。
        # 调用方（image_gen / 前端）据此引导用户「用 comfyui MCP 工具自行搭工作流」
        # 或显式指定 backend，避免静默落到某个固定检查点（如对 dreamshaper-8 的写死默认）。
        default_id = None
    return {"backends": backends, "default": default_id}


# 向后兼容：旧调用方可能引用 save_config；生图配置现统一存于 models.json，不再落独立文件。
def save_config(data: Dict[str, Any]) -> None:  # noqa: D401 - 保留签名以兼容极少数引用
    """兼容保留：写操作已代理到 models_config（见 upsert_backend / set_default / delete_backend）。"""
    return None


def upsert_backend(entry: Dict[str, Any]) -> Dict[str, Any]:
    """新增/更新一个生图后端（代理到 models.json 的 purpose:image 模型条目）。

    entry: {id, name, backend, base_url, model, env_key, checkpoint}
    - backend=="comfyui" → provider "comfyui"（本地端点，免 key）+ 模型条目（model=checkpoint）。
    - "openrouter"/"openai_images"（通用 OpenAI Images 兼容通道）→ provider（默认
      openrouter，base_url 可指向任意兼容端点）+ 模型条目（model=图像模型 slug）。
    """
    from app.models_config import (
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
    from app.models_config import delete_model, load_models, save_models
    delete_model(bid)
    # 若删除的是默认生图后端，清除 default_image_model 标记
    d = load_models()
    if d.get("default_image_model") == bid:
        d["default_image_model"] = None
        save_models(d)
    return load_config()


def set_default(bid: Optional[str]) -> Dict[str, Any]:
    """设置默认生图后端（存于 models.json 的 default_image_model；None=取第一个）。"""
    from app.models_config import load_models, save_models
    d = load_models()
    backends = load_config().get("backends", {})
    if bid and bid not in backends:
        raise ValueError(f"默认后端 '{bid}' 不存在")
    d["default_image_model"] = bid or next(iter(backends), None)
    save_models(d)
    return load_config()
