"""app/config/_signal.py —— 配置变更信号总线（内部模块，不对外导出）。"""
from __future__ import annotations

from typing import Callable, List

_listeners: List[Callable[[str], None]] = []

def on_config_change(callback: Callable[[str], None]) -> Callable[[str], None]:
    """注册一个配置变更回调；返回 callback 本身，便于用作装饰器。"""
    _listeners.append(callback)
    return callback

def notify_config_change(kind: str) -> None:
    """广播配置变更事件。逐个调用已注册回调，单个异常被吞掉不影响其余。"""
    for cb in list(_listeners):
        try:
            cb(kind)
        except Exception:  # noqa: BLE001 - 回调失败不得击穿配置保存主流程
            pass
