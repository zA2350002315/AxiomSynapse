"""向后兼容别名：实际实现位于 app.memory.session_replay。"""
import sys as _sys
from app.memory import session_replay as _impl

_sys.modules[__name__] = _impl
