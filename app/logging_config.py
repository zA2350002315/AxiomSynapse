"""向后兼容别名：实际实现位于 app.infra.logging_config。"""
import sys as _sys
from app.infra import logging_config as _impl

_sys.modules[__name__] = _impl
