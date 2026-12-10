"""向后兼容别名：实际实现位于 app.services.scheduler。"""
import sys as _sys
from app.services import scheduler as _impl

_sys.modules[__name__] = _impl
