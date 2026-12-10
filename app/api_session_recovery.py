"""向后兼容别名：实际实现位于 app.api.session_recovery。"""
import sys as _sys
from app.api import session_recovery as _impl

_sys.modules[__name__] = _impl
