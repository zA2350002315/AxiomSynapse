"""llm_registry —— 主 Agent 与子 Agent 共用的多模型路由注册。"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import logging

from synapse_agent import (
    ClaudeAdapter,
    DeepSeekAdapter,
    GLMAdapter,
    LLMRouter,
    OpenAIAdapter,
    OpenAICompatibleAdapter,
    QwenAdapter,
)

logger = logging.getLogger(__name__)

from app.models.models_config import load_models, seed_defaults

def _resolve_default_adapter(model: Optional[str], env: Dict[str, Any]):
    """按模型名解析一个默认适配器，用于手动指定、但未在 env 显式注册的模型。"""
    if not model:
        return None
    if model.startswith("openrouter/"):
        or_key = env.get("OPENROUTER_API_KEY")
        if not or_key:
            return None
        or_base = env.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
        return OpenAICompatibleAdapter(
            api_key=or_key, model=model.split("/", 1)[1], base_url=or_base
        )
    if model.startswith(("gpt", "o1", "o3")):
        if env.get("OPENAI_API_KEY"):
            return OpenAIAdapter(api_key=env["OPENAI_API_KEY"], model=model)
        return None
    if model.startswith("claude"):
        if env.get("ANTHROPIC_API_KEY"):
            return ClaudeAdapter(api_key=env["ANTHROPIC_API_KEY"], model=model)
        return None
    if model.startswith("glm"):
        if env.get("GLM_API_KEY"):
            return GLMAdapter(api_key=env["GLM_API_KEY"], model=model)
        return None
    if model.startswith("qwen"):
        qkey = env.get("QWEN_API_KEY") or env.get("DASHSCOPE_API_KEY")
        if qkey:
            return QwenAdapter(api_key=qkey, model=model)
        return None
    return DeepSeekAdapter(
        api_key=env.get("DEEPSEEK_API_KEY", ""),
        model=model,
        base_url=env.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
    )

def _adapter_for_entry(entry: Dict[str, Any], providers: Dict[str, Any]):
    """把一个自定义模型条目解析为对应的 BaseLLMAdapter（统一注册入口）。"""
    pid = entry.get("provider")
    p = providers.get(pid)
    if not p:
        raise ValueError(f"provider '{pid}' 未配置")
    if p.get("api_key"):
        key = p["api_key"]
    elif p.get("env_key"):
        key = os.environ.get(p.get("env_key"), "")
    else:
        key = ""
    base = p.get("base_url")
    model = entry["model"]
    wire = p.get("wire_api") or "chat"
    kwargs: Dict[str, Any] = {"api_key": key, "model": model, "base_url": base}
    if entry.get("max_tokens") is not None:
        kwargs["max_tokens"] = entry["max_tokens"]
    if entry.get("temperature") is not None:
        kwargs["temperature"] = entry["temperature"]
    if entry.get("top_p") is not None:
        kwargs["top_p"] = entry["top_p"]
    if entry.get("extra_body"):
        kwargs["extra_body"] = entry["extra_body"]
    if entry.get("reasoning") is not None:
        kwargs["reasoning"] = bool(entry["reasoning"])
    if wire == "responses":
        return OpenAICompatibleAdapter(**kwargs, wire_api="responses")
    if pid == "deepseek" or (model and str(model).startswith("deepseek")):
        return DeepSeekAdapter(**kwargs)
    if wire == "anthropic":
        return ClaudeAdapter(**kwargs)
    return OpenAICompatibleAdapter(**kwargs)

def register_custom_models(router: LLMRouter, data) -> List[str]:
    """把自定义模型池逐条注册进路由器（key = entry["id"]）。"""
    if isinstance(data, dict):
        providers = data.get("providers", {})
        models = data.get("models", [])
    else:
        providers = load_models().get("providers", {})
        models = data or []
    registered = []
    for entry in models:
        if (entry.get("purpose") or "chat") == "image":
            continue
        try:
            adapter = _adapter_for_entry(entry, providers)
            router.register(entry["id"], adapter)
            registered.append(entry["id"])
        except Exception as exc:  # noqa: BLE001 - 单条错误不影响其它模型
            logger.info(f"[models] 注册自定义模型失败 {entry.get('id')}: {exc}")
    return registered

def build_router_from_env(
    router: LLMRouter, env: Dict[str, Any], default_model: Optional[str]
) -> None:
    """构建统一模型路由（主/子 Agent 共用，单一注册路径）。"""
    try:
        seed_defaults(env)
    except Exception as exc:  # noqa: BLE001
        logger.info(f"[models] seed 默认模型失败: {exc}")
    try:
        register_custom_models(router, load_models())
    except Exception as exc:  # noqa: BLE001
        logger.info(f"[models] 加载自定义模型失败: {exc}")
    if default_model in router.available_models():
        router.register(default_model, router.adapter_for(default_model), make_default=True)
    else:
        adapter = _resolve_default_adapter(default_model, env)
        if adapter is not None:
            router.register(default_model, adapter, make_default=True)
        else:
            router._default_model = None

def hot_reload_router(router: LLMRouter, default_model: Optional[str]) -> List[str]:
    """models.json 变更后的热重载：重新注册全部 chat 适配器，移除已删除条目，
    更新默认模型。无需整进程重启。返回当前注册 id。"""
    before = list(router.available_models())
    registered = register_custom_models(router, load_models())
    keep = set(registered)
    for mid in before:
        if mid not in keep:
            router.unregister(mid)
    if default_model and default_model in router.available_models():
        router.register(default_model, router.adapter_for(default_model), make_default=True)
    else:
        router._default_model = None
    return registered
