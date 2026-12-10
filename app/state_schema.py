"""向后兼容别名：实际实现位于 app.services.state_schema。"""
import sys as _sys
from app.services import state_schema as _impl

_sys.modules[__name__] = _impl
