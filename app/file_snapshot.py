"""向后兼容别名：实际实现位于 app.memory.file_snapshot。"""
import sys as _sys
from app.memory import file_snapshot as _impl

_sys.modules[__name__] = _impl
