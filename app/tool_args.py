"""向后兼容别名：实际实现位于 app.services.tool_args。"""
import sys as _sys
from app.services import tool_args as _impl

_sys.modules[__name__] = _impl
