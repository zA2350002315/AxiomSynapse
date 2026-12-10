"""向后兼容别名：实际实现位于 app.services.integration。"""
import sys as _sys
from app.services import integration as _impl

_sys.modules[__name__] = _impl
