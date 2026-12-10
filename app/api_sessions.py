"""向后兼容别名：实际实现位于 app.api.sessions。"""
import sys as _sys
from app.api import sessions as _impl

_sys.modules[__name__] = _impl
