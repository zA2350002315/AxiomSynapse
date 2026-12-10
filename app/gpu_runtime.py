"""向后兼容别名：实际实现位于 app.models.gpu_runtime。"""
import sys as _sys
from app.models import gpu_runtime as _impl

_sys.modules[__name__] = _impl
