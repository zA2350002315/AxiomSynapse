"""向后兼容别名：实际实现位于 app.models.embed_client。"""
import sys as _sys
from app.models import embed_client as _impl

_sys.modules[__name__] = _impl
