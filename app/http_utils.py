"""向后兼容别名：实际实现位于 app.infra.http_utils。"""
import sys as _sys
from app.infra import http_utils as _impl

_sys.modules[__name__] = _impl
