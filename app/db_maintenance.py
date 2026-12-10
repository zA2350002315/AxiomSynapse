"""向后兼容别名：实际实现位于 app.infra.db_maintenance。"""
import sys as _sys
from app.infra import db_maintenance as _impl

_sys.modules[__name__] = _impl
