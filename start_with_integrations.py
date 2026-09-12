"""启动脚本：所有集成模块默认启用，无需环境变量。

用法：
    python start_with_integrations.py

等价于设置 SA_ENABLE_*=true 后运行 python -m app.fastapi_server
"""
import os
import sys
import time
import traceback
from datetime import datetime

# 启用所有集成模块（无需环境变量）
os.environ.setdefault("SA_ENABLE_RAG", "true")
os.environ.setdefault("SA_ENABLE_ORCHESTRATION", "true")
os.environ.setdefault("SA_ENABLE_INTEGRATIONS", "true")
os.environ.setdefault("SA_ENABLE_PLUGINS", "true")
os.environ.setdefault("SA_ENABLE_DURABLE", "true")
os.environ.setdefault("SA_ENABLE_SECURITY", "true")

# 确保项目根目录在 path 中
sys.path.insert(0, ".")
# stdout/stderr 同时落盘 data/logs/server.out（卡住/异常时可直接回看，不再只靠内存控制台）
class _Tee:
    def __init__(self, *streams):
        self._streams = streams
    def write(self, data):
        for s in self._streams:
            try:
                s.write(data)
                s.flush()
            except Exception:
                pass
    def flush(self):
        for s in self._streams:
            try:
                s.flush()
            except Exception:
                pass
    def __getattr__(self, name):
        return getattr(self._streams[0], name)

_srv_log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "logs", "server.out")
os.makedirs(os.path.dirname(_srv_log), exist_ok=True)
_srv_f = open(_srv_log, "a", encoding="utf-8", buffering=1)
sys.stdout = _Tee(sys.__stdout__, _srv_f)
sys.stderr = _Tee(sys.__stderr__, _srv_f)
#
# 在导入任何 app 模块前先把 .env 注入 os.environ：graph_runtime 等会在 import 时
# 按当时环境捕获配置（如节点超时），等到后面 init() 再加载，默认值已被固化。
from app.config import load_dotenv_env as _load_env
for _k, _v in _load_env().items():
    os.environ.setdefault(_k, _v)

# 崩溃日志：带时间戳，不被覆盖
_crash_log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "crash.log")
os.makedirs(os.path.dirname(_crash_log), exist_ok=True)

def _log_crash(msg: str):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        with open(_crash_log, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    print(line, file=sys.stderr, flush=True)

# 全局未捕获异常钩子
def _global_excepthook(exc_type, exc_value, exc_tb):
    _log_crash(f"UNCAUGHT EXCEPTION: {exc_type.__name__}: {exc_value}")
    _log_crash("".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
    sys.__excepthook__(exc_type, exc_value, exc_tb)

sys.excepthook = _global_excepthook

# asyncio 后台任务未捕获异常钩子
def _install_asyncio_excepthook():
    try:
        import asyncio
        orig = asyncio.get_event_loop_policy()
        class CrashLogPolicy(type(orig)):
            def new_event_loop(self):
                loop = super().new_event_loop()
                loop.set_exception_handler(self._handle)
                return loop
            def get_event_loop(self):
                loop = super().get_event_loop()
                if loop.get_exception_handler() is None:
                    loop.set_exception_handler(self._handle)
                return loop
            @staticmethod
            def _handle(loop, context):
                msg = context.get("exception", context.get("message", "unknown"))
                _log_crash(f"ASYNCIO UNHANDLED: {msg}")
                if "exception" in context:
                    _log_crash("".join(traceback.format_exception(
                        type(context["exception"]), context["exception"],
                        context["exception"].__traceback__)))
                loop.default_exception_handler(context)
        asyncio.set_event_loop_policy(CrashLogPolicy())
    except Exception as e:
        _log_crash(f"failed to install asyncio hook: {e}")

_install_asyncio_excepthook()

# 线程未捕获异常钩子
def _thread_excepthook(args):
    _log_crash(f"THREAD UNCAUGHT: {args.exc_type.__name__}: {args.exc_value} in {args.thread}")
    _log_crash("".join(__import__("traceback").format_exception(args.exc_type, args.exc_value, args.exc_traceback)))

import threading
threading.excepthook = _thread_excepthook

# 退出日志
import atexit
@atexit.register
def _log_exit():
    _log_crash(f"PROCESS EXIT (atexit), code={getattr(sys, 'exitcode', 'unknown')}")

import uvicorn
from app.fastapi_server import app
from app.bootstrap import HOST, PORT, init

# 初始化全局状态
init()

# 启动横幅
print(f"\n✦ AxiomSynapse Console（全集成模式）→ http://{HOST}:{PORT}", flush=True)
print("  已启用：RAG / 多智能体编排 / 集成工具 / 插件 / 持久化任务 / 安全合规", flush=True)
print(f"  崩溃日志：{_crash_log}", flush=True)

try:
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
except Exception as e:
    _log_crash(f"UVICORN CRASH: {type(e).__name__}: {e}")
    _log_crash(traceback.format_exc())
    raise
