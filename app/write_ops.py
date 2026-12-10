"""向后兼容别名：实际实现位于 app.services.write_ops。"""
import sys as _sys
from app.services import write_ops as _impl

_sys.modules[__name__] = _impl
