"""向后兼容别名：实际实现位于 app.services.workers_mgr。"""
import sys as _sys
from app.services import workers_mgr as _impl

_sys.modules[__name__] = _impl
