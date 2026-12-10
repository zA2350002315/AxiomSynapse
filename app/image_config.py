"""向后兼容别名：实际实现位于 app.models.image_config。"""
import sys as _sys
from app.models import image_config as _impl

_sys.modules[__name__] = _impl
