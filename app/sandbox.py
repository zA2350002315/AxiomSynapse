"""向后兼容别名：实际实现位于 app.infra.sandbox。"""
import sys as _sys
from app.infra import sandbox as _impl

_sys.modules[__name__] = _impl
