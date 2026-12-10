"""向后兼容别名：实际实现位于 app.services.config_loader。"""
import sys as _sys
from app.services import config_loader as _impl

_sys.modules[__name__] = _impl
