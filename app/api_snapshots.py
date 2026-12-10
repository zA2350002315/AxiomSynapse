"""向后兼容别名：实际实现位于 app.api.snapshots。"""
import sys as _sys
from app.api import snapshots as _impl

_sys.modules[__name__] = _impl
