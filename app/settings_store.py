"""运行时设置持久化。

存储「最大执行步数」「上下文预算」两个运行时可调参数，落盘 runtime_settings.json（项目根）。
环境变量（SA_MAX_STEPS / SA_MAX_CONTEXT_TOKENS）仍具最高优先级，server.py 启动时按
"环境变量 → 持久化文件 → 内置默认值"的顺序解析。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

# 项目根 = 本文件上两级（app/ → 项目根）
_ROOT = Path(__file__).resolve().parents[1]
_CONFIG_PATH = _ROOT / "runtime_settings.json"

DEFAULT_MAX_STEPS = 120
DEFAULT_MAX_CONTEXT_TOKENS = 24000

_DEFAULT: Dict[str, Any] = {
    "max_steps": DEFAULT_MAX_STEPS,
    "max_context_tokens": DEFAULT_MAX_CONTEXT_TOKENS,
}


def load_runtime_settings() -> Dict[str, int]:
    """读取持久化的运行时设置；文件缺失/损坏时回退默认值并尝试修复落盘。"""
    data: Dict[str, Any] = dict(_DEFAULT)
    try:
        if _CONFIG_PATH.is_file():
            data.update(json.loads(_CONFIG_PATH.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001 - 读取异常直接回退默认值
        pass

    try:
        max_steps = int(data.get("max_steps", DEFAULT_MAX_STEPS))
    except (TypeError, ValueError):
        max_steps = DEFAULT_MAX_STEPS

    try:
        max_context_tokens = int(data.get("max_context_tokens", DEFAULT_MAX_CONTEXT_TOKENS))
    except (TypeError, ValueError):
        max_context_tokens = DEFAULT_MAX_CONTEXT_TOKENS

    # 确保文件至少存在一份合法配置（文件缺失时直接写入，避免调用 save 造成递归）
    if not _CONFIG_PATH.is_file():
        try:
            _CONFIG_PATH.write_text(
                json.dumps(
                    {"max_steps": max(1, max_steps), "max_context_tokens": max(2000, max_context_tokens)},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001 - 写失败不影响内存态
            pass

    return {"max_steps": max(1, max_steps), "max_context_tokens": max(2000, max_context_tokens)}


def save_runtime_settings(
    max_steps: int | None = None,
    max_context_tokens: int | None = None,
) -> Dict[str, int]:
    """写入运行时设置并落盘；任一参数为 None 时保留原值。"""
    current = load_runtime_settings()
    if max_steps is not None:
        current["max_steps"] = max(1, int(max_steps))
    if max_context_tokens is not None:
        current["max_context_tokens"] = max(2000, int(max_context_tokens))
    try:
        _CONFIG_PATH.write_text(
            json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:  # noqa: BLE001 - 落盘失败不影响内存态，调用方已 set
        pass
    return current
