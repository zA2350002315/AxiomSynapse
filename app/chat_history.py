"""向后兼容别名：实际实现位于 app.memory.chat_history。"""
import sys as _sys
from app.memory import chat_history as _impl

_sys.modules[__name__] = _impl
