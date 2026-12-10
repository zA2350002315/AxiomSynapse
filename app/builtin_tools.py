"""向后兼容别名：实际实现位于 app.services.builtin_tools。"""
import sys as _sys
from app.services import builtin_tools as _impl

_sys.modules[__name__] = _impl
