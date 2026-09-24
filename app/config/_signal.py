"""app/config/_signal.py —— 配置变更信号总线（内部模块，不对外导出）。

一个极简的回调注册机制：runtime / models 子模块在 save_* 落盘后调用
``notify_config_change(kind)`` 广播变更事件，感兴趣的组件通过
``on_config_change(callback)`` 注册回调以失效各自缓存。

设计约束：
- 本模块零依赖（不 import 任何 app 模块），避免包级循环导入；
- 单个回调抛异常不影响其余回调与主流程（fail-isolated）；
- 回调签名 ``callback(kind: str) -> None``，kind 为 ``"runtime"`` / ``"models"``。
"""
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
