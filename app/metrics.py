"""向后兼容别名：实际实现位于 app.infra.metrics。"""
import sys as _sys
from app.infra import metrics as _impl

_sys.modules[__name__] = _impl
