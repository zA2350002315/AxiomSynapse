"""向后兼容别名：实际实现位于 app.services.structured。"""
import sys as _sys
from app.services import structured as _impl

_sys.modules[__name__] = _impl
