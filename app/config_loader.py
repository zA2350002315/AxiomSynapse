"""统一配置加载器。

从 config.yaml 读取配置，优先级：
1. 环境变量（SA_*）
2. config.yaml
3. 旧文件（runtime_settings.json, hitl_config.json, mcp.json, workers.json）
4. 内置默认值
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

_ROOT = Path(__file__).resolve().parents[1]
_CONFIG_YAML = _ROOT / "config.yaml"

# 内置默认值
_DEFAULTS: Dict[str, Any] = {
    "runtime": {
        "max_steps": 120,
        "max_context_tokens": 60000,
        "tool_lock_tier": "medium",
        "active_tool_groups": ["filesystem", "tavily", "context7", "local"],
    },
    "hitl": {
        "mode": "full",
    },
    "mcp": {
        "servers": {},
    },
    "workers": {},
    "models": {
        "default": "ark/glm-5.3-flash",
        "fast": "ark/glm-5.3-flash",
        "reasoning": "ark/doubao-seed-2.0-pro",
    },
}


def _load_yaml() -> Dict[str, Any]:
    """尝试加载 config.yaml"""
    if not _CONFIG_YAML.exists():
        return {}
    try:
        import yaml
        with open(_CONFIG_YAML, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except ImportError:
        # 没有 PyYAML，用简单解析
        return {}
    except Exception:
        return {}


def _load_old_file(filename: str) -> Dict[str, Any]:
    """加载旧的 JSON 配置文件"""
    path = _ROOT / filename
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _merge(base: Dict, override: Dict) -> Dict:
    """深度合并两个 dict"""
    result = base.copy()
    for k, v in override.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _merge(result[k], v)
        else:
            result[k] = v
    return result


def load_config() -> Dict[str, Any]:
    """加载完整配置（合并所有来源）"""
    # 从旧文件加载
    old_runtime = _load_old_file("runtime_settings.json")
    old_hitl = _load_old_file("hitl_config.json")
    old_mcp = _load_old_file("mcp.json")
    old_workers = _load_old_file("workers.json")

    old_config = {
        "runtime": old_runtime,
        "hitl": old_hitl,
        "mcp": {"servers": old_mcp},
        "workers": old_workers if isinstance(old_workers, dict) else {},
    }

    # 从 config.yaml 加载（优先级更高）
    yaml_config = _load_yaml()

    # 合并：默认值 < 旧文件 < config.yaml < 环境变量
    config = _merge(_DEFAULTS, old_config)
    config = _merge(config, yaml_config)

    # 环境变量覆盖
    if os.environ.get("SA_MAX_STEPS"):
        config["runtime"]["max_steps"] = int(os.environ["SA_MAX_STEPS"])
    if os.environ.get("SA_MAX_CONTEXT_TOKENS"):
        config["runtime"]["max_context_tokens"] = int(os.environ["SA_MAX_CONTEXT_TOKENS"])
    if os.environ.get("SA_HITL_MODE"):
        config["hitl"]["mode"] = os.environ["SA_HITL_MODE"]

    return config


def get_runtime_config() -> Dict[str, Any]:
    """获取运行时配置"""
    return load_config().get("runtime", {})


def get_hitl_config() -> Dict[str, Any]:
    """获取 HITL 配置"""
    return load_config().get("hitl", {})


def get_mcp_config() -> Dict[str, Any]:
    """获取 MCP 配置"""
    return load_config().get("mcp", {})


def get_workers_config() -> Dict[str, Any]:
    """获取子 Agent 配置"""
    return load_config().get("workers", {})


def get_models_config() -> Dict[str, Any]:
    """获取模型配置"""
    return load_config().get("models", {})
