"""运行时单例共享（跨模块无循环依赖）。

为什么需要：``python -m app.server`` 运行时模块名是 ``__main__``，
``sys.modules['app.server']`` 不存在——此时在 agent_engine 里 ``from app.server
import WORKERS`` 会**重新执行整个 server.py**，产生一个全新的空 WorkerManager，
拿不到运行中的子 Agent 表。因此把运行时单例抽到本无依赖模块，
由 server.py 启动时注入、其他模块读取（agent_engine.parallel_delegate 等）。
"""

from __future__ import annotations

from typing import Any, Optional

# server.py 启动时注入 WorkerManager 实例（app.workers_mgr.WorkerManager）
WORKERS: Optional[Any] = None
