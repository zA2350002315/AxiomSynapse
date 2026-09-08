# PyInstaller 打包入口：等价于 `python -m app.fastapi_server`。
# 放在 electron/ 下，构建时通过 --paths=<项目根> 让 `app` 包可被导入。
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import uvicorn
from app.fastapi_server import app
from app.bootstrap import HOST, PORT

if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
