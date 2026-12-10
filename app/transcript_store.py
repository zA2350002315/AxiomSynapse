"""向后兼容别名：实际实现位于 app.memory.transcript_store。"""
import sys as _sys
from app.memory import transcript_store as _impl

_sys.modules[__name__] = _impl
