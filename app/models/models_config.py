"""兼容性 re-export 层：模型/提供商配置的真实实现已迁移到 ``app.config.models``。

本模块**仅为向后兼容保留**——所有旧导入继续工作：
    from app.models.models_config import load_models, save_models, upsert_model, ...

新代码请直接从 ``app.config.models`` 导入。

实现说明：本文件执行末尾会把 ``sys.modules[__name__]`` 指向
``app.config.models`` 模块对象本身（而非本 shim 模块）。这样测试里的
``import app.models.models_config as mc; monkeypatch.setattr(mc, "MODELS_FILE", ...)``
才能 patch 到实现模块的全局变量（函数体读的是自己模块的 ``__globals__``）。
"""
from __future__ import annotations

# 触发实现模块加载，并把公开名字补进本命名空间（shim 自身命名空间随后被替换）
from app.config.models import *  # noqa: F401,F403
# 下划线开头的私有名字 import * 默认不导出，显式补齐（测试会 monkeypatch 它们）
from app.config.models import (  # noqa: F401
    MODELS_FILE,
    WIRE_APIS,
    _models_cache,
    _PROVIDER_ID_RE,
    _MODEL_ID_RE,
    _slug,
    _default_data,
)

import sys as _sys
from app.config import models as _impl

_sys.modules[__name__] = _impl
