"""向后兼容别名：实际实现位于 app.models.local_llm。"""
import sys as _sys
from app.models import local_llm as _impl

_sys.modules[__name__] = _impl
