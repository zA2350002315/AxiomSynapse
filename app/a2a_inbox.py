"""向后兼容别名：实际实现位于 app.a2a.inbox。"""
import sys as _sys
from app.a2a import inbox as _impl

_sys.modules[__name__] = _impl
