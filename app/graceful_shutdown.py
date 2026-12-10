"""向后兼容别名：实际实现位于 app.infra.graceful_shutdown。"""
import sys as _sys
from app.infra import graceful_shutdown as _impl

_sys.modules[__name__] = _impl
