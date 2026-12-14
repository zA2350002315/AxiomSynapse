"""兼容性 re-export 层：运行时设置的真实实现已迁移到 ``app.config.runtime``。

本模块**仅为向后兼容保留**——所有旧导入继续工作：
    from app.services.settings_store import load_runtime_settings, save_runtime_settings
    from app.services.settings_store import DEFAULT_MAX_CONTEXT_TOKENS, DEFAULT_TOOL_GROUPS

新代码请直接从 ``app.config.runtime`` 导入。

实现说明：本文件执行末尾会把 ``sys.modules[__name__]`` 指向
``app.config.runtime`` 模块对象本身（而非本 shim 模块）。这样测试里的
``from app import settings_store as ss; monkeypatch.setattr(ss, "_CONFIG_PATH", ...)``
才能 patch 到实现模块的全局变量（函数体读的是自己模块的 ``__globals__``）。
"""
from __future__ import annotations

# 触发实现模块加载，并把公开名字补进本命名空间（shim 自身命名空间随后被替换）
from app.config.runtime import *  # noqa: F401,F403
# 下划线开头的私有名字 import * 默认不导出，显式补齐（guard_mixin / 测试会访问它们）
from app.config.runtime import (  # noqa: F401
    _CONFIG_PATH,
    _ROOT,
    _DEFAULT,
)

import sys as _sys
from app.config import runtime as _impl

_sys.modules[__name__] = _impl
