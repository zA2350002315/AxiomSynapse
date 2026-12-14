"""兼容性 re-export 层：运行时设置的真实实现已迁移到 ``app.config.runtime``。"""
from __future__ import annotations

from app.config.runtime import *  # noqa: F401,F403
from app.config.runtime import (  # noqa: F401
    _CONFIG_PATH,
    _ROOT,
    _DEFAULT,
)

import sys as _sys
from app.config import runtime as _impl

_sys.modules[__name__] = _impl
