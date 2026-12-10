"""向后兼容别名：实际实现位于 app.models.image_backends。"""
import sys as _sys
from app.models import image_backends as _impl

_sys.modules[__name__] = _impl
