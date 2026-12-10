"""向后兼容别名：实际实现位于 app.api.security。"""
import sys as _sys
from app.api import security as _impl

_sys.modules[__name__] = _impl
