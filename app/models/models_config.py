"""兼容性 re-export 层：模型/提供商配置的真实实现已迁移到 ``app.config.models``。"""
from __future__ import annotations

from app.config.models import *  # noqa: F401,F403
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
