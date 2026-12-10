"""向后兼容别名：实际实现位于 app.infra.structured_logging。"""
import sys as _sys
from app.infra import structured_logging as _impl

_sys.modules[__name__] = _impl
