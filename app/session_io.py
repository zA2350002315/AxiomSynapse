"""向后兼容别名：实际实现位于 app.memory.session_io。"""
import sys as _sys
from app.memory import session_io as _impl

_sys.modules[__name__] = _impl
