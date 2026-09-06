"""启动脚本：所有集成模块默认启用，无需环境变量。"""
import os
import sys

# 导入 server 模块
sys.path.insert(0, ".")
from app.server import (
    HOST, PORT, AGENT, run_async,
    QuietServer, Handler, ensure_agent,
)
from app.models_config import configured_default_base_url, configured_default_model
from app.scheduler import AutomationScheduler

# 先初始化 Agent（确保集成工具注册完成）
print("[startup] 初始化 Agent 引擎（含全部集成模块）...", flush=True)
err = ensure_agent()
if err:
    print(f"[startup] Agent 初始化失败: {err}", flush=True)
else:
    print(f"[startup] Agent 初始化成功，工具数: {len(AGENT.registry.list_tools())}", flush=True)
    # 检查新增工具
    new_tools = [t.name for t in AGENT.registry.list_tools() if t.name in ['rag_search', 'orchestrate', 'fetch_webpage']]
    print(f"[startup] 集成工具: {new_tools}", flush=True)

# 启动横幅
print(f"\n✦ SynapseAgent Console → http://{HOST}:{PORT}")
model_line = configured_default_model() or "(未配置 default_model)"
base_line = configured_default_base_url() or "-"
print(f"  model = {model_line} · base = {base_line}")

# 定时任务调度器
AutomationScheduler(
    get_agent=lambda: AGENT,
    run_async_fn=run_async,
).start()

# 启动服务器
server = QuietServer((HOST, PORT), Handler)
try:
    server.serve_forever()
except KeyboardInterrupt:
    print("\n[server] 收到中断信号，正在关闭…")
finally:
    server.server_close()
