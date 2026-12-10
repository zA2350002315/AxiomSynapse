"""向后兼容别名：实际实现位于 app.infra.log_ring。"""
import sys as _sys
from app.infra import log_ring as _impl

_sys.modules[__name__] = _impl
