"""向后兼容别名：实际实现位于 app.services.graph_export。"""
import sys as _sys
from app.services import graph_export as _impl

_sys.modules[__name__] = _impl
