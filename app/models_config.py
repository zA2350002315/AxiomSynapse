"""向后兼容别名：实际实现位于 app.models.models_config。"""
import sys as _sys
from app.models import models_config as _impl

_sys.modules[__name__] = _impl
