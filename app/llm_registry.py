"""向后兼容别名：实际实现位于 app.models.llm_registry。"""
import sys as _sys
from app.models import llm_registry as _impl

_sys.modules[__name__] = _impl
