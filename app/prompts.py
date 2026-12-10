"""向后兼容别名：实际实现位于 app.models.prompts。"""
import sys as _sys
from app.models import prompts as _impl

_sys.modules[__name__] = _impl
