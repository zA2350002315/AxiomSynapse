"""向后兼容别名：实际实现位于 app.services.hitl_config。"""
import sys as _sys
from app.services import hitl_config as _impl

_sys.modules[__name__] = _impl
