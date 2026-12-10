"""AxiomSynapse 全局状态初始化 —— 从 server.py 抽离（2026-09-08）。

所有全局状态（AGENT / _LOOP / 配置等）统一在这里初始化，
server.py 和 fastapi_server.py 从这里导入，避免重复初始化。

2026-09-11 bootstrap 显式化：init() 产物收敛进 ``AppContext`` dataclass，
新代码经 ``get_context()`` / FastAPI ``Depends(get_ctx)`` 显式获取；
模块级 ``AGENT`` / ``_SVC`` / ``HOST`` 等全局保留作过渡别名（旧 handler 仍读）。

_SVC 和路由表注册仍在 server.py 中（依赖 Handler 类，避免循环依赖）。

初始化顺序（敏感，不能乱）：
1. 加载 .env 配置
2. 配置和环境变量（HOST / PORT / WEB_DIR / ...）
3. 日志环初始化（sys.stdout/stderr 拦截）
4. 事件循环初始化（_LOOP / _IO_WORKERS）
5. 并发状态（_RUNNING / _REQUEST_CACHE）
6. AGENT 初始化（_RT_SETTINGS / AGENT / WORKERS）
7. 集成模块初始化
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import os
import socket
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional
import urllib.error
import urllib.request

from app.a2a_server import build_agent_card, dispatch
from app.state_schema import sp
from app.a2a_registry import A2ARegistry
from app.integration import init_all_integrations
from app.log_ring import _LOG_RING, _RING_LOCK, _mask_log
from app.workers_mgr import load_workers, save_workers
import logging

logger = logging.getLogger(__name__)

# ============================================================================
# 全局变量声明（初始化为 None / 空值，由 init() 赋值）
# ============================================================================

# 配置和环境变量
HOST: str = "127.0.0.1"
PORT: int = 8765
_SELF_IPS: set = set()
WEB_DIR: Path = Path(".")
DEEPSEEK_API_KEY: Optional[str] = None
DEEPSEEK_BASE_URL: str = "https://api.deepseek.com/v1"
SA_A2A_TOKEN: str = ""
FALLBACK_PROMPT: str = ""

# 事件循环和并发
_LOOP: Optional[asyncio.AbstractEventLoop] = None
_IO_WORKERS: int = 8
_RUNNING: Dict[str, Any] = {}
_REQUEST_CACHE: Dict[str, OrderedDict[str, Any]] = {}
_REQUEST_CACHE_MAX: int = 32
_REQUEST_CACHE_TOTAL_MAX: int = 1024
_REQUEST_CACHE_TTL: float = 900.0
_REQUEST_CACHE_ORDER: OrderedDict[tuple[str, str], float] = OrderedDict()
_REQUEST_CACHE_LOCK = threading.RLock()

# AGENT 相关
_RT_SETTINGS: Dict[str, Any] = {}
AGENT = None  # ToolAgent 实例
WORKERS = None  # WorkerManager 实例
AGENT_STARTED: bool = False
AGENT_START_ERROR: Optional[str] = None
_AGENT_LOCK = threading.Lock()

# 静态文件 Content-Type
_STATIC_CTYPE: Dict[str, str] = {}

# 服务容器（在 init() 中初始化）
_SVC = None

# 初始化标记
_initialized: bool = False


# ============================================================================
# 工具函数
# ============================================================================

def _get_self_ips() -> set:
    """获取本机全部网卡 IP（用于自访问鉴权豁免）。"""
    ips = {"127.0.0.1", "::1"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            ips.add(info[4][0])
    except Exception as e:
            logger.warning("操作失败: %s", e)
    return ips


def _init_static_ctype() -> Dict[str, str]:
    """初始化静态文件 Content-Type 映射。"""
    return {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".ico": "image/x-icon",
        ".txt": "text/plain; charset=utf-8",
        ".webmanifest": "application/manifest+json; charset=utf-8",
    }


# ============================================================================
# 配置热加载监听
# ============================================================================

def start_config_watcher():
    """后台监听 models.json / runtime_settings.json，变更即热加载，无需整进程重启。"""
    import threading
    from app.app_paths import WRITABLE_DIR
    base = WRITABLE_DIR
    mp = base / "models.json"
    rp = base / "runtime_settings.json"

    def _mtime(p):
        try:
            return p.stat().st_mtime
        except Exception:
            return 0.0
    snap = {"models": _mtime(mp), "rt": _mtime(rp)}

    def loop():
        while True:
            time.sleep(3)
            if _mtime(mp) != snap["models"]:
                snap["models"] = _mtime(mp)
                try:
                    from app.llm_registry import hot_reload_router
                    from app.config.models import configured_default_model
                    AGENT.model = configured_default_model() or None
                    ids = hot_reload_router(AGENT.router, AGENT.model)
                    logger.info(f"[config] models.json 已热加载，注册 {len(ids)} 个模型")
                except Exception as exc:  # noqa: BLE001
                    logger.info(f"[config] models.json 热加载失败: {exc}")
            if _mtime(rp) != snap["rt"]:
                snap["rt"] = _mtime(rp)
                try:
                    rt = load_runtime_settings()
                    if rt.get("max_steps") is not None:
                        AGENT.max_steps = int(rt["max_steps"])
                    if rt.get("max_context_tokens"):
                        AGENT.max_context_tokens = int(rt["max_context_tokens"])
                    logger.info("[config] runtime_settings 已热加载（工具组变更需重启生效）")
                except Exception as exc:  # noqa: BLE001
                    logger.info(f"[config] runtime_settings 热加载失败: {exc}")

    threading.Thread(target=loop, daemon=True).start()


# 主初始化函数
# ============================================================================

def init(force: bool = False) -> None:
    """初始化全部全局状态（不含 _SVC 和路由表，那些在 server.py 中）。

    Args:
        force: 强制重新初始化（默认只初始化一次）
    """
    global _initialized
    if _initialized and not force:
        return

    # ------------------------------------------------------------------
    # 1. 加载 .env 配置
    # ------------------------------------------------------------------
    from app.mcp_servers import load_env
    for _k, _v in load_env().items():
        os.environ.setdefault(_k, _v)

    # ------------------------------------------------------------------
    # 2. 配置和环境变量
    # ------------------------------------------------------------------
    global HOST, PORT, _SELF_IPS, WEB_DIR, DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL
    global SA_A2A_TOKEN, FALLBACK_PROMPT

    HOST = os.environ.get("SA_HOST", "127.0.0.1")
    PORT = int(os.environ.get("SA_PORT", "8765"))
    # P2 还债：非回环绑定 + 默认 JWT 密钥 → 启动前拒绝（在服务监听前检查）
    from app.security.auth import enforce_jwt_production_policy
    enforce_jwt_production_policy()
    _SELF_IPS = _get_self_ips()
    from app.app_paths import WEB_DIR  # 只读前端资源（冻结态位于 _MEIPASS）
    os.makedirs(WEB_DIR / "generated", exist_ok=True)
    DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY")
    DEEPSEEK_BASE_URL = os.environ.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1"
    SA_A2A_TOKEN = os.environ.get("SA_A2A_TOKEN", "")

    # 降级纯聊天用 prompt
    from app.prompts import build_fallback_prompt as _build
    FALLBACK_PROMPT = _build()

    # ------------------------------------------------------------------
    # 3. 日志环初始化（sys.stdout/stderr 拦截）
    # ------------------------------------------------------------------
    from app.log_ring import _TeeStream
    # windowed 冻结（console=False）下 stdout/stderr 为 None：落盘到日志文件
    if sys.stdout is None:
        from app.app_paths import LOG_DIR
        sys.stdout = open(LOG_DIR / 'backend_stdout.log', 'a', encoding='utf-8', buffering=1)
    if sys.stderr is None:
        from app.app_paths import LOG_DIR
        sys.stderr = open(LOG_DIR / 'backend_stderr.log', 'a', encoding='utf-8', buffering=1)
    if not isinstance(sys.stdout, _TeeStream):
        sys.stdout = _TeeStream(sys.stdout)
    if not isinstance(sys.stderr, _TeeStream):
        sys.stderr = _TeeStream(sys.stderr)

    # 统一日志格式（SA_LOG_FORMAT=json|text，默认 text）：在 stdout 包装后初始化，
    # 保证 handler 落到 TeeStream（可落盘可回显）。
    try:
        from app.logging_config import setup_service_logging
        setup_service_logging()
    except Exception as _le:  # noqa: BLE001 - 日志配置失败不阻塞启动
        logger.info(f"[bootstrap] 日志配置初始化失败: {_le}")

    # ------------------------------------------------------------------
    # 4. 事件循环初始化
    # ------------------------------------------------------------------
    global _LOOP, _IO_WORKERS

    _LOOP = asyncio.new_event_loop()
    _IO_WORKERS = int(os.environ.get("SA_IO_WORKERS") or max(8, min(32, (os.cpu_count() or 4) * 4)))
    _LOOP.set_default_executor(concurrent.futures.ThreadPoolExecutor(
        max_workers=_IO_WORKERS, thread_name_prefix="synapse-io"))
    threading.Thread(target=_LOOP.run_forever, name="synapse-loop", daemon=True).start()

    # ------------------------------------------------------------------
    # 5. 并发状态（已在全局声明时初始化为空，这里无需额外操作）
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # 6. AGENT 初始化
    # ------------------------------------------------------------------
    global _RT_SETTINGS, AGENT, WORKERS, AGENT_STARTED, AGENT_START_ERROR

    from app.settings_store import load_runtime_settings
    from app.hitl_config import load_hitl
    from app.models_config import configured_default_model
    from app.agent_engine import ToolAgent
    from app.config_loader import get_setting

    _RT_SETTINGS = load_runtime_settings()

    # trace echo：环境变量 SA_TRACE_ECHO 保持权威（既有契约），同时让配置项
    # misc.trace_echo（SA_MISC__TRACE_ECHO）生效（2026-09-11：原为死配置）。
    from app.config import get_config
    _trace_echo = os.environ.get("SA_TRACE_ECHO") == "1" or bool(get_config().misc.trace_echo)

    AGENT = ToolAgent(
        which="all",
        model=configured_default_model(),
        echo=_trace_echo,
        api_key=DEEPSEEK_API_KEY,
        active_groups=_RT_SETTINGS.get("active_tool_groups"),
        hitl_mode=get_setting("hitl.mode", load_hitl()),
        max_steps=int(get_setting("runtime.max_steps", _RT_SETTINGS["max_steps"])),
        max_empty_yields=int(os.environ.get("SA_MAX_EMPTY_YIELDS", "3")),
        max_context_tokens=int(get_setting("runtime.max_context_tokens", _RT_SETTINGS["max_context_tokens"])),
        memory_path=os.environ.get("SA_MEMORY_PATH"),
        checkpoint_path=os.environ.get("SA_CHECKPOINT_DB"),
    )

    # 子 Agent 动态管理器
    from app.workers_mgr import WorkerManager
    WORKERS = WorkerManager()
    import app.runtime
    app.runtime.WORKERS = WORKERS

    start_config_watcher()
    AGENT_STARTED = False
    AGENT_START_ERROR = None

    # ------------------------------------------------------------------
    # 7. 静态文件 Content-Type
    # ------------------------------------------------------------------
    global _STATIC_CTYPE
    _STATIC_CTYPE = _init_static_ctype()

    # ------------------------------------------------------------------
    # 8. 集成模块初始化在 ensure_agent() 中调用（需要 AGENT.registry）
    # ------------------------------------------------------------------

    # 初始化服务容器
    global _SVC, _CTX
    _SVC = _Services()
    _CTX = AppContext(svc=_SVC, host=HOST, port=PORT,
                      self_ips=_SELF_IPS, a2a_token=SA_A2A_TOKEN, web_dir=WEB_DIR)

    _initialized = True

    # 数据库维护：TTL 清理旧 transcripts/ledger/checkpoints + VACUUM
    try:
        from app.db_maintenance import run_all_maintenance
        _maint = run_all_maintenance()
        logger.info(f"[bootstrap] 数据库维护完成: {_maint}")
    except Exception as _e:
        logger.info(f"[bootstrap] 数据库维护跳过: {_e}")

    # ------------------------------------------------------------------
    # 9. 会话恢复检测（任务5）：把上次标记为 running 的会话标记为 interrupted
    # ------------------------------------------------------------------
    try:
        from app import session_checkpoint as _sc
        _sc.setup_shutdown_hooks()
        # 整合到现有 GracefulShutdownManager：优雅关闭前落盘所有进行中会话
        try:
            from app.graceful_shutdown import get_shutdown_manager
            get_shutdown_manager().register_shutdown_callback(
                _sc._save_all_active_on_shutdown)
        except Exception:
            pass
        _n = _sc.mark_interrupted_on_startup()
        if _n > 0:
            logger.info(f"[bootstrap] 检测到 {_n} 个未完成会话，已标记为 interrupted")
        # 自动恢复：SA_AUTO_RECOVERY=true（默认）时列出最近 interrupted 会话
        _auto = os.environ.get("SA_AUTO_RECOVERY", "true").lower() != "false"
        if _auto and _n > 0:
            _interrupted = _sc.list_interrupted_sessions()
            if _interrupted:
                _latest = _interrupted[0]
                logger.info(
                    "[bootstrap] 自动恢复已启用，最近未完成会话: "
                    + _latest.get("thread_id", "")[-8:]
                    + "（通过 POST /api/sessions/{id}/recover 手动恢复）"
                )
    except Exception as _e:  # noqa: BLE001
        logger.info(f"[bootstrap] 会话恢复检测跳过: {_e}")

    logger.info(f"[bootstrap] 全局状态初始化完成（{HOST}:{PORT}）")


def is_initialized() -> bool:
    """检查是否已初始化。"""
    return _initialized


# ============================================================================
# 工具函数（从 server.py 迁移）
# ============================================================================

def build_fallback_prompt(model_name: str = "") -> str:
    """兼容转发：真身在 app/prompts.py（提示词唯一真源）。"""
    from app.prompts import build_fallback_prompt as _build
    return _build(model_name)


def _get_request_id(body: dict) -> str:
    """生成请求幂等 ID：优先用 message_id，否则用 user_msg 的 hash。"""
    message_id = body.get("message_id")
    if message_id:
        return f"msg:{message_id}"
    messages = body.get("messages", [])
    user_msg = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            user_msg = m.get("content", "")
            if isinstance(user_msg, list):
                user_msg = " ".join(c.get("text", "") for c in user_msg if isinstance(c, dict))
            break
    return f"hash:{hashlib.md5(user_msg.encode('utf-8')).hexdigest()[:16]}"


def _get_cached_request(thread_id: str, request_id: str) -> Optional[dict]:
    """获取缓存的请求结果（正在进行或已完成）。"""
    now = time.monotonic()
    with _REQUEST_CACHE_LOCK:
        _prune_request_cache(now)
        thread_cache = _REQUEST_CACHE.get(thread_id)
        if not thread_cache or request_id not in thread_cache:
            return None
        key = (thread_id, request_id)
        _REQUEST_CACHE_ORDER[key] = now
        _REQUEST_CACHE_ORDER.move_to_end(key)
        thread_cache.move_to_end(request_id)
        return thread_cache[request_id]


def _drop_cached_request(thread_id: str, request_id: str) -> None:
    thread_cache = _REQUEST_CACHE.get(thread_id)
    if thread_cache:
        thread_cache.pop(request_id, None)
        if not thread_cache:
            _REQUEST_CACHE.pop(thread_id, None)
    _REQUEST_CACHE_ORDER.pop((thread_id, request_id), None)


def _request_is_active(key: tuple[str, str]) -> bool:
    entry = _REQUEST_CACHE.get(key[0], {}).get(key[1])
    event = (entry or {}).get("async_event")
    return event is not None and not event.is_set()


def _prune_request_cache(now: float) -> None:
    for key, cached_at in list(_REQUEST_CACHE_ORDER.items()):
        if now - cached_at < _REQUEST_CACHE_TTL:
            continue
        if _request_is_active(key):
            _REQUEST_CACHE_ORDER[key] = now
            _REQUEST_CACHE_ORDER.move_to_end(key)
        else:
            _drop_cached_request(*key)


def _evict_oldest_completed(thread_id: Optional[str] = None) -> bool:
    for key in list(_REQUEST_CACHE_ORDER):
        if thread_id is not None and key[0] != thread_id:
            continue
        if not _request_is_active(key):
            _drop_cached_request(*key)
            return True
    return False


def _cache_request(thread_id: str, request_id: str, entry: dict) -> Optional[dict]:
    """缓存请求结果。"""
    now = time.monotonic()
    with _REQUEST_CACHE_LOCK:
        _prune_request_cache(now)
        thread_cache = _REQUEST_CACHE.setdefault(thread_id, OrderedDict())
        if request_id in thread_cache:
            key = (thread_id, request_id)
            _REQUEST_CACHE_ORDER[key] = now
            _REQUEST_CACHE_ORDER.move_to_end(key)
            thread_cache.move_to_end(request_id)
            return thread_cache[request_id]
        while len(thread_cache) >= _REQUEST_CACHE_MAX:
            if not _evict_oldest_completed(thread_id):
                _REQUEST_CACHE.pop(thread_id, None)
                return None
            thread_cache = _REQUEST_CACHE.setdefault(thread_id, OrderedDict())
        while len(_REQUEST_CACHE_ORDER) >= _REQUEST_CACHE_TOTAL_MAX:
            if not _evict_oldest_completed():
                if not thread_cache:
                    _REQUEST_CACHE.pop(thread_id, None)
                return None
        thread_cache[request_id] = entry
        _REQUEST_CACHE_ORDER[(thread_id, request_id)] = now
        return entry


def _clear_request_cache(thread_id: str) -> None:
    with _REQUEST_CACHE_LOCK:
        for request_id in list(_REQUEST_CACHE.get(thread_id, ())):
            _drop_cached_request(thread_id, request_id)


def run_async(coro, timeout: float = 300.0):
    """在常驻事件循环上执行协程并同步等待结果。
    超时即放弃等待并取消底层协程。
    """
    finished = threading.Event()

    async def wait_for_result():
        try:
            return await coro
        finally:
            finished.set()

    fut = asyncio.run_coroutine_threadsafe(wait_for_result(), _LOOP)
    try:
        return fut.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        fut.cancel()
        raise
    except KeyboardInterrupt:
        fut.cancel()
        finished.wait(timeout=5)
        raise


async def await_engine(coro):
    """Await and cancel engine work on the loop that owns its MCP transports."""
    if _LOOP is None or asyncio.get_running_loop() is _LOOP:
        return await coro
    return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, _LOOP))


class _ClientGone(Exception):
    """SSE 客户端提前断开：写入 wfile 失败。"""


def _sse_frame(payload: dict) -> bytes:
    """SSE 事件帧：data: {json}\n\n"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def _static_ctype(file: Path) -> str:
    """按扩展名返回静态文件 Content-Type。"""
    return _STATIC_CTYPE.get(file.suffix.lower(), "application/octet-stream")


# ============================================================================
# 服务容器 / Agent 懒启动 / 降级直连（从 server.py 迁移）
# ============================================================================

class _Services:
    """server 共享服务 / 全局状态快照，供外置路由处理器访问。"""

    def __init__(self):
        self.AGENT = AGENT
        self.WORKERS = WORKERS
        self.ensure_agent = ensure_agent
        self.run_async = run_async
        self.call_deepseek = call_deepseek
        self._RUNNING = _RUNNING
        self.A2ARegistry = A2ARegistry
        self.build_agent_card = build_agent_card
        self.dispatch = dispatch
        self.HOST = HOST
        self.PORT = PORT
        self._LOG_RING = _LOG_RING
        self._RING_LOCK = _RING_LOCK
        self._mask_log = _mask_log
        self.load_workers = load_workers
        self.save_workers = save_workers
        self.build_fallback_prompt = build_fallback_prompt
        self.replay_manager = None
        self._REQUEST_CACHE = _REQUEST_CACHE
        self.get_request_id = _get_request_id
        self.get_cached_request = _get_cached_request
        self.cache_request = _cache_request


# ============================================================================
# AppContext —— 显式应用上下文（2026-09-11 bootstrap 显式化）
# ============================================================================

@dataclass
class AppContext:
    """bootstrap 产物的唯一显式持有者。

    替代散落的全局单例：FastAPI 路由经 ``Depends(get_ctx)`` 注入，
    测试可直接构造/替换，不再 monkeypatch 模块级变量。

    过渡期兼容：模块级 ``AGENT`` / ``_SVC`` / ``HOST`` 等全局仍保留并由
    ``init()`` 赋值，``get_context()`` 返回默认实例；新代码面向 ctx 编程。
    """
    svc: "_Services"
    host: str
    port: int
    self_ips: set
    a2a_token: str
    web_dir: Path

    @property
    def agent(self):
        return self.svc.AGENT

    @property
    def workers(self):
        return self.svc.WORKERS

    @property
    def running(self) -> Dict[str, Any]:
        """在跑任务的注册表（thread_id → 状态）。"""
        return self.svc._RUNNING

    def ensure_agent(self) -> str:
        """确保 Agent 引擎就绪，返回错误信息（空串=成功）。"""
        return self.svc.ensure_agent()

    def run_async(self, coro, timeout: float = 300.0):
        return self.svc.run_async(coro, timeout=timeout)


_CTX: Optional[AppContext] = None


def get_context() -> AppContext:
    """获取默认 AppContext（未初始化时先执行 init()）。"""
    global _CTX
    if _CTX is None:
        init()
    if _CTX is None:  # init 异常路径下保持可诊断
        raise RuntimeError("bootstrap.init() 未产生 AppContext")
    return _CTX


def ensure_agent() -> str:
    """确保 Agent 引擎就绪；失败返回错误信息（调用方降级纯聊天）。

    线程安全：ThreadingHTTPServer 下多请求并发首调时，用锁保证
    start + 子 Agent sync 只执行一次（否则 worker 的 delegate 工具会重复注册）。
    """
    global AGENT_STARTED, AGENT_START_ERROR
    if AGENT_STARTED:
        return ""
    if AGENT_START_ERROR is not None:
        return AGENT_START_ERROR
    with _AGENT_LOCK:
        if AGENT_STARTED:
            return ""
        if AGENT_START_ERROR is not None:
            return AGENT_START_ERROR
        try:
            names = run_async(AGENT.start("all"))
            AGENT_STARTED = True
            logger.info(f"[agent] 引擎就绪，注册 {len(names)} 个真实 MCP 工具")
            try:
                from app.ws_manager import bus
                bus.publish("agent", {"status": "ready", "tools": len(names), "ts": time.time()})
            except Exception as e:
                logger.warning("发布 agent ready WS 事件失败: %s", e)
            # 初始化新模块集成（RAG / 多智能体 / 预构建工具集 / 可观测性）
            # 所有集成都通过环境变量控制，默认禁用，不影响现有功能
            _durable_executor = None
            try:
                _integration_result = init_all_integrations(AGENT.registry, agent_getter=lambda: AGENT)
                _durable_executor = _integration_result.get("durable_execution", {}).get("task_executor")
                _total_extra = (len(_integration_result.get("extra_tools", []))
                               + len(_integration_result.get("rag_tools", []))
                               + len(_integration_result.get("orchestration_tools", [])))
                if _total_extra > 0:
                    logger.info(f"[integration] 额外工具注册完成: {_total_extra} 个")
                # 保存会话回放管理器到共享状态
                _obs = _integration_result.get("observability", {})
                if "replay_manager" in _obs:
                    _SVC.replay_manager = _obs["replay_manager"]
            except Exception as exc:  # noqa: BLE001 - 集成失败不影响主引擎
                logger.info(f"[integration] 集成初始化失败（不影响主引擎）: {exc}")
            # 初始化插件管理器（配置插件目录 + 发现插件 + 加载启用的插件）
            try:
                from app.plugins import get_plugin_manager
                plugin_mgr = get_plugin_manager(plugins_dir="data/plugins")
                plugin_mgr.set_registry(AGENT.registry)
                manifests = plugin_mgr.discover()
                loaded = 0
                for manifest in manifests:
                    if plugin_mgr.install(manifest):
                        if manifest.enabled:
                            if plugin_mgr.enable(manifest.name):
                                loaded += 1
                logger.info(f"[plugins] 插件管理器初始化完成：发现 {len(manifests)} 个，加载 {loaded} 个")
            except Exception as exc:  # noqa: BLE001 - 插件初始化失败不影响主引擎
                logger.info(f"[plugins] 插件管理器初始化失败（不影响主引擎）: {exc}")
            # 引擎就绪后同步子 Agent（workers.json 配置驱动，可动态启停）
            try:
                run_async(WORKERS.sync(AGENT, load_workers()))
                logger.info(f"[agent] 子 Agent 同步完成：{WORKERS.running()}")
            except Exception as exc:  # noqa: BLE001 - 子 Agent 失败不影响主引擎
                logger.info(f"[agent] 子 Agent 同步失败: {exc}")
            # 启动扫描程序目录（重启不丢注册表：ProgramRegistry 内存态会因重启归零，
            # 这里把 programs/*.json 重新逐个过验收门注册；fail-closed 语义不变）
            try:
                AGENT.scan_programs_dir()
            except Exception as exc:  # noqa: BLE001 - 程序扫描失败不影响主引擎
                logger.info(f"[agent] 程序目录扫描失败: {exc}")
            if _durable_executor is not None:
                try:
                    recovered = run_async(_durable_executor.recover_on_startup())
                    logger.info("[durable] 启动恢复已调度 %d 个任务", recovered)
                except Exception:
                    logger.exception("[durable] 启动恢复失败")
            # 本地模型懒加载：不在服务启动时自动启动，用户配置/选择后才启动
            def _init_local():
                global _RESTORED_MGR
                try:
                    from app.local_llm import get_manager
                    mgr = get_manager()
                    _RESTORED_MGR = mgr  # 模块级强引用
                    # 不在服务启动时自动启动，改成按需启动
                    logger.info(f"[local-llm] 已初始化，按需启动模式")
                except Exception as exc:  # noqa: BLE001
                    logger.info(f"[local-llm] 初始化失败: {exc}")
            import threading
            threading.Thread(target=_init_local, daemon=True).start()
            # 自注册到 A2A 生态（供本机其他实例通过 a2a_registry 发现本实例，同机用）
            # 引擎就绪后写入真实 AgentCard（含工具技能），避免伙伴目录里本机卡片技能为空
            # 本机 registry 自注册卡片 base 跟随 HOST：回环模式->127.0.0.1，真实IP模式->真实IP；
            # 跨机发现仍走 /.well-known 端点（按 Host 头动态生成 url）。
            try:
                _self_host = HOST if HOST not in ("0.0.0.0", "") else "127.0.0.1"
                base = f"http://{_self_host}:{PORT}"
                A2ARegistry().register(
                    f"{HOST}:{PORT}",
                    f"{base}/.well-known/agent-card.json",
                    name="AxiomSynapse",
                    card=build_agent_card(AGENT, base),
                )
            except Exception:  # noqa: BLE001
                pass
            return ""
        except Exception as exc:  # noqa: BLE001
            AGENT_START_ERROR = f"{type(exc).__name__}: {exc}"
            logger.info(f"[agent] 引擎启动失败（/api/chat 降级为纯聊天）: {AGENT_START_ERROR}")
            try:
                from app.ws_manager import bus
                bus.publish("agent", {"status": "failed", "error": AGENT_START_ERROR, "ts": time.time()})
            except Exception as e:
                    logger.warning("操作失败: %s", e)
            return AGENT_START_ERROR


def call_deepseek(messages: list, model: str, temperature: float = 0.7) -> str:
    """降级路径：同步调用 DeepSeek /chat/completions。"""
    from app.security.context import execution_owner
    from app.security.limits import (
        DailyTokenLimitExceeded, acquire_model_slot, estimate_token_reservation,
        record_daily_token_usage, release_daily_token_reservation,
        release_model_slot, reserve_daily_token_usage,
    )
    owner = execution_owner.get()
    slot = acquire_model_slot()
    if slot is False:
        raise DailyTokenLimitExceeded("并发模型调用已达上限，请稍后重试")
    try:
        reservation_id = reserve_daily_token_usage(
            owner, estimate_token_reservation(messages, {"max_tokens": 4096}, 4096))
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": 4096,
            "stream": False,
        }
        req = urllib.request.Request(
            f"{DEEPSEEK_BASE_URL}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            release_daily_token_reservation(reservation_id)
            raise RuntimeError(f"LLM HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}") from exc
        except urllib.error.URLError as exc:
            release_daily_token_reservation(reservation_id)
            raise RuntimeError(f"DeepSeek 网络错误: {exc.reason}") from exc
        if not record_daily_token_usage(
                owner, data.get("usage"), reservation_id=reservation_id):
            raise DailyTokenLimitExceeded("模型服务未返回 Token 用量，今日模型调用已停止")
        return data["choices"][0]["message"]["content"]
    finally:
        if slot:
            release_model_slot()
