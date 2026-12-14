"""运行时单例共享（跨模块无循环依赖）。"""

from __future__ import annotations

from typing import Any, Optional

WORKERS: Optional[Any] = None
