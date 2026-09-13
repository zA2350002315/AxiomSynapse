"""HITL（人工审批）模式配置。

三种模式：
- default 默认权限：仅敏感工具（写文件 / 删文件 / 执行代码 / DB 写 / Git 写等）走人工审批，其余直接执行。
- full    完全控制：所有工具直接执行，不再挂起审批（免反复审批）。
- strict  始终审批：任何工具调用都先人工审批（最保守）。

配置落盘 hitl_config.json（项目根），仅存模式名，不存任何凭据。
"""

from __future__ import annotations

import json
from pathlib import Path

# 项目根 = 本文件上两级（app/ → 项目根）
from app.app_paths import WRITABLE_DIR as _ROOT
_CONFIG_PATH = _ROOT / "hitl_config.json"

VALID_MODES = ("default", "full", "strict")

MODE_LABELS = {
    "default": "默认权限（敏感工具需审批）",
    "full": "完全控制（免审批，直接执行）",
    "strict": "始终审批（所有工具先审批）",
}

_DEFAULT = {"mode": "default"}


def load_hitl() -> str:
    """读取当前 HITL 模式；文件缺失/损坏/非法值一律回退 default 并落盘。"""
    try:
        if _CONFIG_PATH.is_file():
            data = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
            mode = data.get("mode")
            if mode in VALID_MODES:
                return mode
    except Exception:  # noqa: BLE001 - 任何读取异常都回退默认值
        pass
    # 回退：确保落盘一份合法配置
    try:
        _CONFIG_PATH.write_text(json.dumps(_DEFAULT, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return "default"


def save_hitl(mode: str) -> str:
    """写入 HITL 模式并落盘；非法值忽略、返回当前有效模式。"""
    if mode not in VALID_MODES:
        return load_hitl()
    try:
        _CONFIG_PATH.write_text(
            json.dumps({"mode": mode}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:  # noqa: BLE001 - 落盘失败不影响内存态，调用方已 set
        pass
    return mode
