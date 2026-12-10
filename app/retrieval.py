"""向后兼容别名：实际实现位于 app.memory.retrieval。"""
import sys as _sys
from app.memory import retrieval as _impl

_sys.modules[__name__] = _impl
