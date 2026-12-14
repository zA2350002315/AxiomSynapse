"""llm_registry —— 主 Agent 与子 Agent 共用的多模型路由注册。

按 env 凭据自动把各厂商适配器接入同一个 LLMRouter，并按模型名解析
「未在 env 显式注册、但被手动指定」的默认适配器（如 worker 的 model 字段）。

设计要点：
- 单一真相源：所有模型（chat + image 生图通道）统一记录在 models.json
  （providers + models）。首次启动若为空，seed_defaults(env) 按凭据注入默认
  配置；运行时只走 register_custom_models 一条注册路径，不再有 env 硬编码注册
  或模型名前缀猜测分支。
- max_tokens / temperature 可在模型条目可选配置；未配置则回退 SA_MAX_TOKENS
  环境变量（全局）与适配器默认 8192。
- _resolve_default_adapter 仅作兜底：默认模型若被用户删除、不在 models.json
  时，按模型名前缀建适配器，避免引擎启动失败。
"""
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
    """按模型名解析一个默认适配器，用于手动指定、但未在 env 显式注册的模型。

    返回 BaseLLMAdapter 或 None（凭据缺失 / 未指定默认模型）。
    """
    # 未配置默认模型时（models.json 无 default_model）不建适配器——绝不猜一个内置模型。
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
    # 兜底：deepseek 及其它一律用 DeepSeek 适配器（由 DEEPSEEK_API_KEY 驱动）
    return DeepSeekAdapter(
        api_key=env.get("DEEPSEEK_API_KEY", ""),
        model=model,
        base_url=env.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
    )


def _adapter_for_entry(entry: Dict[str, Any], providers: Dict[str, Any]):
    """把一个自定义模型条目解析为对应的 BaseLLMAdapter（统一注册入口）。

    走其 provider 块的 base_url + 从环境变量读取的 key（key 不落盘）。
    provider.wire_api 决定适配器类型：anthropic → ClaudeAdapter（端点 /v1/messages），
    chat / responses 由 OpenAICompatibleAdapter 使用对应协议。
    max_tokens 优先级：条目显式 > 适配器默认(含 SA_MAX_TOKENS env) > 8192；
    temperature 可选透传。purpose(chat/image) 不影响适配器类型，仅作生图通道标记。
    """
    pid = entry.get("provider")
    p = providers.get(pid)
    if not p:
        raise ValueError(f"provider '{pid}' 未配置")
    # 优先直存 api_key（连接范式），回退 env[env_key]（兼容 .env 注入）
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
    # 条目显式 max_tokens / temperature 覆盖；缺省交由适配器默认（含 SA_MAX_TOKENS env → 8192）
    if entry.get("max_tokens") is not None:
        kwargs["max_tokens"] = entry["max_tokens"]
    if entry.get("temperature") is not None:
        kwargs["temperature"] = entry["temperature"]
    if entry.get("top_p") is not None:
        kwargs["top_p"] = entry["top_p"]
    if entry.get("extra_body"):
        kwargs["extra_body"] = entry["extra_body"]
    # 推理模型标记：条目可显式声明 ``reasoning: true/false``，注入适配器后优先于
    # llm.py 的关键词启发式。子串匹配（"glm"/"think" 等）必然有误判与漏判——
    # 误判给非推理模型塞 reasoning_content 占位、漏判则 DeepSeek 类直接 400，
    # 所以新增真实推理模型都要在 models.json 里显式标注。
    if entry.get("reasoning") is not None:
        kwargs["reasoning"] = bool(entry["reasoning"])
    # deepseek 走专用适配器：处理 reasoning_content 回传等 thinking 模式细节，
    # 不能套通用 OpenAI 兼容内核，否则 DeepSeek 会 403「reasoning_content 必须回传」。
    if wire == "responses":
        return OpenAICompatibleAdapter(**kwargs, wire_api="responses")
    if pid == "deepseek" or (model and str(model).startswith("deepseek")):
        return DeepSeekAdapter(**kwargs)
    if wire == "anthropic":
        return ClaudeAdapter(**kwargs)
    return OpenAICompatibleAdapter(**kwargs)


def register_custom_models(router: LLMRouter, data) -> List[str]:
    """把自定义模型池逐条注册进路由器（key = entry["id"]）。

    data 为 models.json 全量 {providers, models}（也可只传 models 列表，此时 provider 块取自全局）。
    返回成功注册的 id 列表。
    """
    if isinstance(data, dict):
        providers = data.get("providers", {})
        models = data.get("models", [])
    else:
        providers = load_models().get("providers", {})
        models = data or []
    registered = []
    for entry in models:
        # purpose:image 的生图通道不进聊天路由（避免聊天模型列表被生图端点污染）；
        # 生图由 image_config/image_backends 独立通道处理，不占用 chat adapter 槽位。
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
    """构建统一模型路由（主/子 Agent 共用，单一注册路径）。

    - 若 models.json 尚未配置，先 seed_defaults(env) 注入默认 providers+models
      （含生图通道），使配置只有「models.json 唯一真相源」这一个来源。
    - 之后统一走 register_custom_models 一条路径完成注册（chat + image 全部覆盖）。
    - 兜底：默认模型若仍未被注册（用户删除了默认模型条目），按模型名前缀
      _resolve_default_adapter 建适配器，避免引擎因缺默认模型而启动失败。
    """
    # 1) 首次启动 seed（models.json 为空才注入；已配置则跳过，不覆盖用户改动）
    try:
        seed_defaults(env)
    except Exception as exc:  # noqa: BLE001
        logger.info(f"[models] seed 默认模型失败: {exc}")
    # 2) 统一注册路径：chat + image 全部来自 models.json
    try:
        register_custom_models(router, load_models())
    except Exception as exc:  # noqa: BLE001
        logger.info(f"[models] 加载自定义模型失败: {exc}")
    # 3) 默认模型显式化（模型路由治理）：router._default_model 必须等于配置的
    #    default_model，而非「第一个注册的模型」——注册顺序曾让 model=None 的调用
    #    静默落到 openrouter image 模型（401 User not found，2026-09-05 实测）。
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
