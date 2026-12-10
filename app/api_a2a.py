"""向后兼容别名：实际实现位于 app.api.a2a。"""
import sys as _sys
from app.api import a2a as _impl

_sys.modules[__name__] = _impl
