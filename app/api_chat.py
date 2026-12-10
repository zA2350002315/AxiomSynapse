"""向后兼容别名：实际实现已按域拆分至 app.api.{chat,chat_control,program,rag,orchestration}。"""
import sys as _sys
from app.api import chat as _impl

_sys.modules[__name__] = _impl
