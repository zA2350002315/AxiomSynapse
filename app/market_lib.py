"""向后兼容别名：实际实现位于 app.services.market_lib。"""
import sys as _sys
from app.services import market_lib as _impl

_sys.modules[__name__] = _impl
