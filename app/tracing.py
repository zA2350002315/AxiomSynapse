"""向后兼容别名：实际实现位于 app.infra.tracing。"""
import sys as _sys
from app.infra import tracing as _impl

_sys.modules[__name__] = _impl
