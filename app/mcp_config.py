"""向后兼容别名：实际实现位于 app.mcp.config。"""
import sys as _sys
from app.mcp import config as _impl

_sys.modules[__name__] = _impl
