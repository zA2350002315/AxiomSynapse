# PyInstaller 打包入口：等价于 `python -m app.fastapi_server`。
import os
import sys

# 仅开发态需要把项目根加入 sys.path；冻结态模块已随包，无需处理。
if not getattr(sys, "frozen", False):
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)

import uvicorn
from app.fastapi_server import app
from app.bootstrap import HOST, PORT

if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
