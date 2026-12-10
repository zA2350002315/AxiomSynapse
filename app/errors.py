"""向后兼容别名：实际实现位于 app.infra.errors。"""
import sys as _sys
from app.infra import errors as _impl

_sys.modules[__name__] = _impl
