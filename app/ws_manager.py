"""向后兼容别名：实际实现位于 app.infra.ws_manager。"""
import sys as _sys
from app.infra import ws_manager as _impl

_sys.modules[__name__] = _impl
