"""启动脚本：所有集成模块默认启用，无需环境变量。

用法：
    python start_with_integrations.py

等价于设置 SA_ENABLE_*=true 后运行 python -m app.fastapi_server
"""
import os
import sys

# 启用所有集成模块（无需环境变量）
os.environ.setdefault("SA_ENABLE_RAG", "true")
os.environ.setdefault("SA_ENABLE_ORCHESTRATION", "true")
os.environ.setdefault("SA_ENABLE_INTEGRATIONS", "true")
os.environ.setdefault("SA_ENABLE_PLUGINS", "true")
os.environ.setdefault("SA_ENABLE_DURABLE", "true")
os.environ.setdefault("SA_ENABLE_SECURITY", "true")

# 确保项目根目录在 path 中
sys.path.insert(0, ".")

import uvicorn
from app.fastapi_server import app
from app.bootstrap import HOST, PORT, init

# 初始化全局状态
init()

# 启动横幅
print(f"\n✦ AxiomSynapse Console（全集成模式）→ http://{HOST}:{PORT}", flush=True)
print("  已启用：RAG / 多智能体编排 / 集成工具 / 插件 / 持久化任务 / 安全合规", flush=True)

# 启动 FastAPI 服务器
uvicorn.run(app, host=HOST, port=PORT, log_level="info")
