"""向后兼容别名：实际实现位于 app.services.automation_store。"""
import sys as _sys
from app.services import automation_store as _impl

_sys.modules[__name__] = _impl
