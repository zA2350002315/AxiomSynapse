"""AxiomSynapse 本地 Web 服务 —— 静态前端 + 真实工具 Agent 端点。

- 标准库实现（http.server + urllib + asyncio），零第三方依赖；
- 全局常驻事件循环：MCP 适配器（子进程 reader/Future）绑定单一 loop，
  handler 线程经 ``run_coroutine_threadsafe`` 提交任务（跨线程安全）；
- API key 只存在服务端（环境变量优先，勿在生产硬编码）；
- HTTP 路由外置：``do_GET/do_POST/do_DELETE`` 查统一路由注册表
  （method + path -> handler），域逻辑按 ``api_chat/api_models/api_skills/
  api_a2a/api_files/api_system`` 拆分，行为与原 if/elif 分发完全一致。

端点::

    GET  /              → web/index.html
    POST /api/chat      {messages, thread_id, model} → {reply,tools_used} | {pending,tool_call} | {error}
    POST /api/resume    {thread_id, decision, note}  → 同上（审批回执）
    GET  /api/tools     → 已注册工具清单

运行::

    python -m app.server      # http://127.0.0.1:8765
"""
import asyncio
import concurrent.futures
import json
import os
import queue
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Optional
import socket

from app.agent_engine import ToolAgent
from app.mcp_servers import load_env
from app.hitl_config import load_hitl, save_hitl
from app.settings_store import load_runtime_settings, save_runtime_settings, DEFAULT_TOOL_GROUPS
from app.a2a_server import build_agent_card, dispatch, message_send  # A2A 协议层（spec 1.0）
from app.a2a_registry import A2ARegistry  # A2A 生态注册中心（发现层）
# 路由处理器（域逻辑外置）：仅定义函数，运行期经 Handler.svc 访问 server 共享状态，
# 不反向 import app.server，规避 python -m app.server 双初始化。
from app import api_chat, api_models, api_skills, api_a2a, api_files, api_system, api_sessions, api_artifacts, api_mcp, api_market
from app.artifacts import ARTIFACTS_ROOT
from app.integration import init_all_integrations, record_chat_request

# 加载 .env 配置（进程环境变量优先，.env 提供默认值；密钥一律不入代码）
for _k, _v in load_env().items():
    os.environ.setdefault(_k, _v)

HOST = os.environ.get("SA_HOST", "127.0.0.1")
PORT = int(os.environ.get("SA_PORT", "8765"))

# 本机全部网卡 IP（用于自访问鉴权豁免：绑定 0.0.0.0 时，从本机真实 IP 自访问也视为本机，
# 避免被当成外部来源 401 挡住；对端（不同机器）IP 不在此集合，仍走 Bearer）。
def _get_self_ips():
    ips = {"127.0.0.1", "::1"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            ips.add(info[4][0])
    except Exception:
        pass
    return ips

_SELF_IPS = _get_self_ips()
WEB_DIR = Path(__file__).resolve().parents[1] / "web"
# 生图落盘目录（image_gen 工具写入，前端经 /generated/<file> 访问）
os.makedirs(WEB_DIR / "generated", exist_ok=True)

DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = os.environ.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1"
# 默认模型不再由后端硬编码常量提供（原 DEEPSEEK_MODEL 已删除）——唯一来源是
# models.json 的 default_model，经 app.models_config.configured_default_model() 读取。
# 保留 DEEPSEEK_BASE_URL / DEEPSEEK_API_KEY 仅供 /api/chat 的降级直连通道使用。
# A2A RPC 端点 Bearer Token：非空时，外部 SendMessage/GetTask 必须带 Authorization: Bearer <此值>；
# 留空则放行（本地开发兼容）。你与对端共享同一密钥即可双向互通。
SA_A2A_TOKEN = os.environ.get("SA_A2A_TOKEN", "")

# 小E 人设（降级纯聊天时使用；Agent 模式的 system prompt 在 app/prompts.py）
def build_fallback_prompt(model_name: str = "") -> str:
    """兼容转发：真身在 app/prompts.py（提示词唯一真源）。"""
    from app.prompts import build_fallback_prompt as _build

    return _build(model_name)


FALLBACK_PROMPT = build_fallback_prompt()  # 降级纯聊天用，主系统提示词在 app.prompts.build_system_prompt


# ============================================================================
# 运行日志环：截获 stdout/stderr 的 print，供前端 GET /api/logs 查看
# （内存环形缓冲，最多保留 2000 行；服务重启即清空）
# 条目 = (ts, text, level)；level 按内容推断（error > warn > ok > info）
# ============================================================================

_SERVER_START_TIME = __import__("time").time()
_LOG_RING: "deque" = deque(maxlen=2000)
_RING_LOCK = threading.Lock()
_RING_LINE_MAX = 600  # 环内单行截断（完整行仍输出终端；前端要全文走 trace/工具详情）
_LOG_SUBSCRIBERS: "dict" = {}  # SSE 订阅者：conn_id -> queue.Queue（实时推送）
_LOG_SEQ = 0  # 全局递增序号（SSE 重连快照去重用）

_LEVEL_ERR = re.compile(r"error|traceback|exception|failed|失败|异常|错误|✗|❌|getaddrinfo", re.I)
_LEVEL_WARN = re.compile(r"warn|warning|告警|警告|⚠|降级|超时|timeout|retry", re.I)
_LEVEL_OK = re.compile(r"✓|✅|完成|就绪|成功|ok\b|已保存|已生成", re.I)


# 结构化解析：从引擎 print 的平面文本里提取可过滤/聚合的字段。
# 例：[tool:abc12345] powershell ✓ 0.60s  →  {tag:"tool", thread:"abc12345",
#      tool:"powershell", ok:True, dur_ms:600}
_TAG_RE = re.compile(r"^\[([a-z_]+)(?::([^\]]+))?\]", re.I)
_STEP_RE = re.compile(r"step=(\d+)")
_DUR_RE = re.compile(r"耗时=([\d.]+)s")
_TOOLDUR_RE = re.compile(r"[✓✗]\s+([\d.]+)s")
_IN_RE = re.compile(r"\bin=(\d+)")
_OUT_RE = re.compile(r"\bout=(\d+)")
_HIT_RE = re.compile(r"命中=(\d+)")
_RATE_RE = re.compile(r"命中率=([\d.]+)")
_TOOLSLEN_RE = re.compile(r"tools_len=(\d+)")
_HISTLEN_RE = re.compile(r"hist_len=(\d+)")

# 标签分类（前端过滤维度）：把 18 种引擎标签归并为 6 类
_TAG_CATEGORY = {
    "llm": "llm", "preq": "llm", "tail_sizes": "llm", "catalog": "llm", "lite": "llm",
    "tool": "tool", "plan": "tool", "planner": "tool",
    "memory": "memory", "transcript": "memory",
    "yield": "guard", "budget": "guard", "dup": "guard", "anomaly": "guard",
    "mcp": "system", "scheduler": "system", "longtask": "system", "resume": "system",
    "skill": "system", "groups": "system",
}


def _parse_log_fields(text: str) -> dict:
    """平面日志行 → 结构化字段（best-effort，解析不出就返回空字段）。"""
    f: dict = {}
    m = _TAG_RE.match(text or "")
    if not m:
        return f
    tag = (m.group(1) or "").lower()
    f["tag"] = tag
    f["cat"] = _TAG_CATEGORY.get(tag, "system")
    if m.group(2):
        f["thread"] = m.group(2)

    if (mm := _STEP_RE.search(text)):
        f["step"] = int(mm.group(1))
    if (mm := _DUR_RE.search(text)):
        f["dur_ms"] = int(float(mm.group(1)) * 1000)
    elif (mm := _TOOLDUR_RE.search(text)):
        f["dur_ms"] = int(float(mm.group(1)) * 1000)
    if (mm := _IN_RE.search(text)):
        f["in_tokens"] = int(mm.group(1))
    if (mm := _OUT_RE.search(text)):
        f["out_tokens"] = int(mm.group(1))
    if (mm := _HIT_RE.search(text)):
        f["cache_hit"] = int(mm.group(1))
    if (mm := _RATE_RE.search(text)):
        f["cache_rate"] = float(mm.group(1))
    if (mm := _TOOLSLEN_RE.search(text)):
        f["tools_len"] = int(mm.group(1))
    if (mm := _HISTLEN_RE.search(text)):
        f["hist_len"] = int(mm.group(1))

    if tag == "tool":
        # [tool:xxx] <name> ✓/✗ <dur>s
        body = text[m.end():].strip()
        parts = body.split()
        if parts:
            f["tool"] = parts[0]
        if "✓" in text:
            f["ok"] = True
        elif "✗" in text:
            f["ok"] = False
    elif "✓" in text:
        f["ok"] = True
    elif "✗" in text or "错误=" in text:
        f["ok"] = False
    return f


def _infer_level(text: str) -> str:
    if _LEVEL_ERR.search(text):
        return "error"
    if _LEVEL_WARN.search(text):
        return "warn"
    if _LEVEL_OK.search(text):
        return "ok"
    return "info"


def _broadcast(ts: float, text: str, level: str, seq: int, fields: dict) -> None:
    """推送给所有 SSE 订阅者（慢订阅者丢弃，靠增量轮询兜底）。"""
    for q in list(_LOG_SUBSCRIBERS.values()):
        try:
            q.put_nowait({"ts": ts, "text": text, "level": level, "seq": seq, "f": fields})
        except queue.Full:
            pass
    # WebSocket 事件总线推送（logs 主题）
    try:
        from app.ws_manager import bus
        bus.publish("logs", {"ts": ts, "text": text, "level": level, "seq": seq, "f": fields})
    except Exception:
        pass


def _ring_append(line: str) -> None:
    global _LOG_SEQ
    text = line if len(line) <= _RING_LINE_MAX else line[:_RING_LINE_MAX] + "…（截断）"
    level = _infer_level(text)
    fields = _parse_log_fields(text)
    ts = time.time()
    with _RING_LOCK:
        _LOG_SEQ += 1
        seq = _LOG_SEQ
        _LOG_RING.append((ts, text, level, seq, fields))
    _broadcast(ts, text, level, seq, fields)

# 敏感信息打码：sk-* 密钥 / Bearer 令牌 / XXX_KEY=xxx / Authorization 头
# 注：KEY= 的值若以 sk- 开头交给 sk- 分支处理，保留前缀更友好
_LOG_SECRET = re.compile(
    r"(sk-[A-Za-z0-9_\-]{6})[A-Za-z0-9_\-]+"
    r"|(Bearer\s+)[A-Za-z0-9._\-]+"
    r"|([A-Za-z0-9_]*KEY\s*[=:]\s*)((?!sk-)[^\s,;]+)"
    r"|([A-Za-z0-9_]*[Tt]oken\s*[=:]\s*)((?!sk-)[^\s,;]+)",
    re.I,
)


def _mask_log(text: str) -> str:
    """日志脱敏：密钥/令牌只留前缀，其余打 ***。"""
    def _rep(m: "re.Match") -> str:
        for g in m.groups():
            if g:
                return g + "***"
        return "***"
    return _LOG_SECRET.sub(_rep, text)


class _TeeStream:
    """把 print 同时写入内存日志环（不吞原输出）。线程安全由 _RING_LOCK 保证。"""

    def __init__(self, original):
        self._orig = original

    def write(self, s: str) -> int:
        try:
            self._orig.write(s)
        except Exception:  # noqa: BLE001 — 原流异常不影响日志环
            pass
        if s and s.strip():
            for line in s.splitlines():
                if line.strip():
                    _ring_append(line.rstrip())
        return len(s)

    def flush(self):
        try:
            self._orig.flush()
        except Exception:  # noqa: BLE001
            pass

    def isatty(self) -> bool:
        return False


# 全局接管：所有模块的 print（含 MCP 适配器转发）都进日志环
sys.stdout = _TeeStream(sys.stdout)
sys.stderr = _TeeStream(sys.stderr)


# ============================================================================
# 全局常驻事件循环（MCP 适配器 loop-bound，必须单一 loop）
# ============================================================================

_LOOP = asyncio.new_event_loop()
# 统一有界的默认 executor（2026-09-02 架构修复）：LLM/DB/图片/工具等同步 IO 默认经
# asyncio.to_thread 走 loop 的默认 executor。原隐式池上限=min(32, cpu+4) 且无治理——
# 高并发阻塞任务（如并发 LLM + SQLite）互相抢占同一池，一类阻塞可饿死另一类。此处显式
# 创建有界池并设为默认 executor：上限用 SA_IO_WORKERS 调（默认 8~32），满载排队而非无限建线程。
_IO_WORKERS = int(os.environ.get("SA_IO_WORKERS") or max(8, min(32, (os.cpu_count() or 4) * 4)))
_LOOP.set_default_executor(concurrent.futures.ThreadPoolExecutor(
    max_workers=_IO_WORKERS, thread_name_prefix="synapse-io"))
threading.Thread(target=_LOOP.run_forever, name="synapse-loop", daemon=True).start()

# 一键终止开关：thread_id -> 正在运行的 future（/api/stop 取消）
_RUNNING: "dict" = {}
# 请求幂等性：thread_id -> {request_id -> {"future": Future} or {"result": dict}}
# 同一 thread 的同一消息重复发送时，直接复用已有结果，不重复执行
_REQUEST_CACHE: "dict" = {}
_REQUEST_CACHE_MAX = 32  # 每个 thread 最多缓存的请求数（LRU 淘汰）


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
    import hashlib
    return f"hash:{hashlib.md5(user_msg.encode('utf-8')).hexdigest()[:16]}"


def _get_cached_request(thread_id: str, request_id: str) -> Optional[dict]:
    """获取缓存的请求结果（正在进行或已完成）。"""
    thread_cache = _REQUEST_CACHE.get(thread_id)
    if not thread_cache:
        return None
    return thread_cache.get(request_id)


def _cache_request(thread_id: str, request_id: str, entry: dict) -> None:
    """缓存请求结果。"""
    if thread_id not in _REQUEST_CACHE:
        _REQUEST_CACHE[thread_id] = {}
    thread_cache = _REQUEST_CACHE[thread_id]
    # LRU 淘汰：超过上限时删除最旧的
    if len(thread_cache) >= _REQUEST_CACHE_MAX:
        oldest = next(iter(thread_cache))
        del thread_cache[oldest]
    thread_cache[request_id] = entry



def run_async(coro, timeout: float = 300.0):
    """在常驻事件循环上执行协程并同步等待结果（handler 线程内调用）。
    超时即放弃等待并取消底层协程，避免任务空转占住事件循环资源。
    """
    fut = asyncio.run_coroutine_threadsafe(coro, _LOOP)
    try:
        return fut.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        # 超时：不再干等，取消底层协程（2026-09-02 架构修复——防止挂飞任务长期占用 loop）
        fut.cancel()
        raise


class _ClientGone(Exception):
    """SSE 客户端提前断开：写入 wfile 失败。用于触发「断开即取消 agent 任务」语义。

    2026-09-02 架构修复：此前断连只让 handler 线程静默退出，`AGENT.run` 对应 future
    无人接收仍继续跑完，空耗 LLM 配额/占用资源；断连应等价于用户主动停止。
    """


# SSE 事件帧：data: {json}\n\n
def _sse_frame(payload: dict) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


_STATIC_CTYPE = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}


def _static_ctype(file: Path) -> str:
    """按扩展名返回静态文件 Content-Type（浏览器拒绝执行错误 MIME 的 CSS/JS）。"""
    return _STATIC_CTYPE.get(file.suffix.lower(), "application/octet-stream")


# ============================================================================
# 全局 Agent 引擎（懒启动：首次 /api/chat 时初始化 MCP Servers + 组装图）
# ============================================================================

# 运行时设置（环境变量 > 持久化文件 > 内置默认值）
_RT_SETTINGS = load_runtime_settings()

# 默认模型 = 纯配置驱动的唯一真相源（models.json 的 default_model）。
# 必须在 ToolAgent 构造点就设进 self.model——不在 _active_model() 等取模型处加 `or` 兜底，
# 那会掩盖「构造点没传 model」的 bug（曾导致节点回落到 deepseek 等无余额模型 → 402）。
from app.models_config import configured_default_model as _configured_default_model  # noqa: E402

AGENT = ToolAgent(
    which="all",
    model=_configured_default_model(),  # 源头设对：self.model 指向配置默认模型
    echo=os.environ.get("SA_TRACE_ECHO") == "1",  # SA_TRACE_ECHO=1 打开节点级轨迹日志
    api_key=DEEPSEEK_API_KEY,
    # 工具组白名单：持久化于 runtime_settings.json（设置面板/POST /api/groups 改动落盘，
    # 重启保持）；未配置(None)=全量注入（用户要求不设启动白名单）。
    # browser(~20 长schema 工具)/a2a(暂停)/fetch(http_get 可代) 默认不注入；功能无损：
    # 模型经 enable_tool_group 元工具按需激活（llm_node 无损兜底）或设置面板手动开。
    # null = 用户显式选择全量注入。
    active_groups=_RT_SETTINGS.get("active_tool_groups"),  # None=全量（不设启动白名单）
    hitl_mode=os.environ.get("SA_HITL_MODE") or load_hitl(),  # HITL 审批模式（SA_HITL_MODE 可覆盖；默认落盘 hitl_config.json）
    max_steps=int(os.environ.get("SA_MAX_STEPS", _RT_SETTINGS["max_steps"])),
    # 连续"无产出"工具调用（超时/失败/空返回）达此值即强制收尾（防换方法试错死循环）
    max_empty_yields=int(os.environ.get("SA_MAX_EMPTY_YIELDS", "3")),
    max_context_tokens=int(os.environ.get("SA_MAX_CONTEXT_TOKENS", _RT_SETTINGS["max_context_tokens"])),  # 上下文 token 预算
    memory_path=os.environ.get("SA_MEMORY_PATH"),  # 隔离实例记忆库（A/B/灰度用，避免污染生产 memory.db）
    checkpoint_path=os.environ.get("SA_CHECKPOINT_DB"),  # 会话持久化隔离（体验副本用，避免恢复到主实例线程）
)
# 子 Agent 动态管理器（workers.json 配置驱动）
from app.workers_mgr import WorkerManager, load_workers, save_workers  # noqa: E402

WORKERS = WorkerManager()
# 注入运行时单例：parallel_delegate 等模块读它拿子 Agent 表
# （不能直接 from app.server import WORKERS——python -m 时本模块名是 __main__，
#  在其他模块重新 import 会二次执行本文件产生全新空 WorkerManager）
import app.runtime  # noqa: E402
app.runtime.WORKERS = WORKERS
AGENT_STARTED = False
AGENT_START_ERROR = None
_AGENT_LOCK = threading.Lock()  # 懒启动并发保护：多请求同时触发 ensure_agent 只初始化一次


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
            print(f"[agent] 引擎就绪，注册 {len(names)} 个真实 MCP 工具", flush=True)
            try:
                from app.ws_manager import bus
                bus.publish("agent", {"status": "ready", "tools": len(names), "ts": time.time()})
            except Exception:
                pass
            # 初始化新模块集成（RAG / 多智能体 / 预构建工具集 / 可观测性）
            # 所有集成都通过环境变量控制，默认禁用，不影响现有功能
            try:
                _integration_result = init_all_integrations(AGENT.registry, agent_getter=lambda: AGENT)
                _total_extra = (len(_integration_result.get("extra_tools", []))
                               + len(_integration_result.get("rag_tools", []))
                               + len(_integration_result.get("orchestration_tools", [])))
                if _total_extra > 0:
                    print(f"[integration] 额外工具注册完成: {_total_extra} 个", flush=True)
                # 保存会话回放管理器到共享状态
                _obs = _integration_result.get("observability", {})
                if "replay_manager" in _obs:
                    _SVC.replay_manager = _obs["replay_manager"]
            except Exception as exc:  # noqa: BLE001 - 集成失败不影响主引擎
                print(f"[integration] 集成初始化失败（不影响主引擎）: {exc}", flush=True)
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
                print(f"[plugins] 插件管理器初始化完成：发现 {len(manifests)} 个，加载 {loaded} 个", flush=True)
            except Exception as exc:  # noqa: BLE001 - 插件初始化失败不影响主引擎
                print(f"[plugins] 插件管理器初始化失败（不影响主引擎）: {exc}", flush=True)
            # 引擎就绪后同步子 Agent（workers.json 配置驱动，可动态启停）
            try:
                run_async(WORKERS.sync(AGENT, load_workers()))
                print(f"[agent] 子 Agent 同步完成：{WORKERS.running()}", flush=True)
            except Exception as exc:  # noqa: BLE001 - 子 Agent 失败不影响主引擎
                print(f"[agent] 子 Agent 同步失败: {exc}", flush=True)
            # 启动扫描程序目录（重启不丢注册表：ProgramRegistry 内存态会因重启归零，
            # 这里把 programs/*.json 重新逐个过验收门注册；fail-closed 语义不变）
            try:
                AGENT.scan_programs_dir()
            except Exception as exc:  # noqa: BLE001 - 程序扫描失败不影响主引擎
                print(f"[agent] 程序目录扫描失败: {exc}", flush=True)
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
            print(f"[agent] 引擎启动失败（/api/chat 降级为纯聊天）: {AGENT_START_ERROR}", flush=True)
            try:
                from app.ws_manager import bus
                bus.publish("agent", {"status": "failed", "error": AGENT_START_ERROR, "ts": time.time()})
            except Exception:
                pass
            return AGENT_START_ERROR


def call_deepseek(messages: list, model: str, temperature: float = 0.7) -> str:
    """降级路径：同步调用 DeepSeek /chat/completions。"""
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
        return data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"LLM HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"DeepSeek 网络错误: {exc.reason}") from exc


class Handler(BaseHTTPRequestHandler):
    request_id: str = ""

    def _init_request(self):
        """请求初始化：生成 request_id，用于全链路追踪。"""
        import uuid
        self.request_id = uuid.uuid4().hex[:16]

    def _success(self, data=None, **extra):
        """统一成功响应：{ok: true, data, request_id, ...extra}"""
        resp = {"ok": True, "request_id": self.request_id}
        if data is not None:
            resp["data"] = data
        resp.update(extra)
        self._json(200, resp)

    def _error(self, code: int, message: str, error_code: str = "UNKNOWN_ERROR", details: dict = None):
        """统一错误响应：{ok: false, error, error_code, message, request_id, details?}"""
        resp = {
            "ok": False,
            "error": message,
            "error_code": error_code,
            "message": message,
            "request_id": self.request_id,
        }
        if details:
            resp["details"] = details
        self._json(code, resp)

    def log_message(self, fmt, *args):  # 精简访问日志
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8", no_cache: bool = False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if self.request_id:
            self.send_header("X-Request-ID", self.request_id)
        if no_cache:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: dict):
        # 兜底：响应对象若含不可 JSON 序列化字段，json.dumps 会抛错，
        # 而 _send 已在抛错前发出 200 头 → 客户端收到 0 字节空响应（难诊断）。
        # 此处先 try，失败则降级成 500 错误包并打日志，绝不发空 body。
        try:
            payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            print(f"[server] _json 序列化失败（已降级 500）: {type(exc).__name__}: {exc} | "
                  f"data_repr={repr(data)[:300]}", flush=True)
            payload = json.dumps(
                {"error": "响应序列化失败（已降级）",
                 "detail": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False).encode("utf-8")
            code = 500
        self._send(code, payload)

    def _read_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"bad request: {exc}") from exc

    # ---------- 鉴权 ----------
    def _check_a2a_bearer(self) -> bool:
        """A2A RPC 端点鉴权：未配置 SA_A2A_TOKEN 则放行（本地开发兼容），配置了则必须匹配。"""
        tok = SA_A2A_TOKEN
        if not tok:
            return True
        return self.headers.get("Authorization", "") == f"Bearer {tok}"

    def _is_local(self) -> bool:
        """伙伴目录为管理面，仅放行本机来源（127.0.0.1 / ::1 / 绑定的 HOST / 本机真实网卡 IP）。
        绑定 0.0.0.0（全网卡）时，从本机真实 IP 自访问也视为本机，避免被当外部 401 挡住。"""
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1", HOST):
            return True
        if HOST in ("0.0.0.0", ""):
            return ip in _SELF_IPS
        return False

    def _web_ok(self) -> bool:
        """Web/API 面鉴权（0.0.0.0 对外时的第二道闸）：
        本机来源免鉴权（前端用 127.0.0.1 打开设置照常用）；
        外部来源必须带 Bearer <SA_A2A_TOKEN>，否则 401。
        A2A 发现卡片 /.well-known 例外（保持公开，供生态发现）。"""
        if self._is_local():
            return True
        return self._check_a2a_bearer()

    # ---- 工作目录（SA_WORKDIR）：设置面板可改任意磁盘路径，即时生效 + 落盘 .env ----
    @staticmethod
    def _current_workdir() -> str:
        from app import sandbox
        return str(sandbox._workdir())

    def _set_workdir(self, raw: str) -> Optional[str]:
        """校验并设置工作目录：任意绝对路径（自动创建）；空值恢复默认 <项目>/workspace。"""
        from app import sandbox
        raw = raw.strip().strip('"').strip("'")
        if not raw:
            raw = ""  # 空 → 默认
        try:
            p = sandbox._workdir() if not raw else Path(raw).expanduser()
            p.mkdir(parents=True, exist_ok=True)
        except (OSError, ValueError) as exc:
            return f"工作目录不可用：{exc}"
        os.environ["SA_WORKDIR"] = raw  # 进程内即时生效
        try:
            self._persist_env_key("SA_WORKDIR", raw)  # 落盘 .env，重启保持
        except OSError as exc:
            return f"已即时生效但写入 .env 失败：{exc}"
        return None

    @staticmethod
    def _persist_env_key(key: str, value: str) -> None:
        """把 KEY=value 写入 .env（存在则替换该行，保持其它内容）。"""
        from app.mcp_servers import ENV_PATH
        lines: List[str] = []
        if ENV_PATH.exists():
            lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
        idx = next((i for i, l in enumerate(lines)
                    if l.strip().startswith(key + "=")), None)
        new_line = f"{key}={value}"
        if idx is not None:
            lines[idx] = new_line
        else:
            lines.append(new_line)
        ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ---- SSE 流式辅助（深度依赖 handler 连接，保留在 Handler）----
    def _sse_log(self, data: dict) -> None:
        """写一条 SSE data 帧并立即 flush（长连接实时）。"""
        self.wfile.write(("data: " + json.dumps(data, ensure_ascii=False) + "\n\n").encode("utf-8"))
        self.wfile.flush()


    def _sse_cached_result(self, result: dict):
        """把缓存结果作为 SSE 流发送（幂等性命中时用，不重复执行）。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(payload: dict) -> None:
            try:
                self.wfile.write(_sse_frame(payload))
                self.wfile.flush()
            except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
                pass  # 客户端断开，忽略

        # 直接发送最终结果（不逐字流式，因为已经缓存了完整结果）
        if result.get("reply"):
            emit({"type": "token", "content": result["reply"]})
        emit({"type": "done",
              "reply": result.get("reply"),
              "tools_used": result.get("tools_used", []),
              "tool_calls": result.get("tool_calls", []),
              "images": result.get("images", []),
              "step_count": result.get("step_count"),
              "degraded": result.get("degraded"),
              "memories_used": result.get("memories_used", 0),
              "thinking_logs": result.get("thinking_logs", []),
              "skills_used": result.get("skills_used", []),
              "engine_warns": result.get("engine_warns", []),
              "plan": result.get("plan", []),
              "a2a_delegations": result.get("a2a_delegations", []),
              "cached": True})  # 标记这是缓存结果

    def _sse_chat(self, thread_id: str, user_msg: str, model: str, request_id: str = None):
        """SSE 流式聊天：token 增量实时下发；事件类型 token / pending / done / error。

        on_token 在引擎工作线程执行，不能直接写 wfile —— 用 queue 桥接到本
        handler 线程消费后写响应，保证线程安全与顺序。
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        # 一次性 SSE 流：done/error 后关闭连接（否则前端 reader.read() 永久挂起）
        self.send_header("Connection", "close")
        self.end_headers()

        # 心跳间隔：空闲期（长工具调用 / 模型思考 / 规划）不写任何字节会被中间网络
        # 设备按空闲超时切断。SSE 规范中 ":" 开头的行为注释，客户端忽略；前端
        # sse.ts 只处理 "data:" 行，天然兼容，无需改动前端。
        _HEARTBEAT_S = 10.0
        last_write = time.monotonic()

        def emit(payload: dict) -> None:
            nonlocal last_write
            try:
                self.wfile.write(_sse_frame(payload))
                self.wfile.flush()
            except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError) as e:
                # 客户端提前断开：写入即失败。抛出 _ClientGone 让外层取消正在运行的
                # agent 任务（否则无人接收仍继续跑完，空耗 LLM 配额，2026-09-02 架构修复）。
                raise _ClientGone from e
            last_write = time.monotonic()

        err = ensure_agent()
        if err:
            emit({"type": "error", "error": err})
            return

        q: "queue.Queue" = queue.Queue()

        def on_token(text: str) -> None:
            # 空串 = 轮次重置标记：llm_node 每次生成前发一个，前端清空本轮累积——
            # 否则多轮 LLM（工具轮先导文本/质量门重写/反思修订）的增量全部叠进
            # 同一气泡，最终 reply 变成"N 次开头复读"的拼接串（2026-09-02 实测事故）。
            if text == "":
                q.put(("token_reset", ""))
            else:
                q.put(("token", text))

        def on_reasoning(text: str) -> None:
            # 实时思考通道（2026-09-06）：reasoning delta 独立帧下发，前端逐字展开
            # 深度思考折叠块。空串 = 思考段重置（新一轮 LLM 的 reasoning 独立成段）。
            if text == "":
                q.put(("reasoning_reset", ""))
            else:
                q.put(("reasoning", text))

        # 轨迹真·实时：随 SSE 流增量下发 tracer 事件（前端轮询降级为兜底通道）。
        # 快照必须在 run 启动前打——否则 run_start 可能在调度与快照之间溜掉。
        sent_keys: set = set()
        for e in AGENT.tracer.events():
            if e.get("thread_id") == thread_id:
                sent_keys.add((e.get("event"), e.get("ts")))

        def drain_trace() -> None:
            fresh = [
                e for e in AGENT.tracer.events()
                if e.get("thread_id") == thread_id
                and (e.get("event"), e.get("ts")) not in sent_keys
            ]
            if not fresh:
                return
            for e in fresh:
                sent_keys.add((e.get("event"), e.get("ts")))
            emit({"type": "trace", "events": fresh})

        fut = None  # 断连/_ClientGone 分支可能引用，先占位
        # 幂等性：缓存 future，让重复请求能等待
        if request_id:
            import concurrent.futures
            _sse_fut = concurrent.futures.Future()
            _cache_request(thread_id, request_id, {"future": _sse_fut})
        try:
            fut = asyncio.run_coroutine_threadsafe(
                AGENT.run(thread_id, user_msg, stream=True,
                          on_token=on_token, on_reasoning=on_reasoning, model=model), _LOOP
            )
            _RUNNING[thread_id] = fut  # 注册到终止开关表
            try:
                # 边执行边消费 token 队列；token 在本线程写 wfile。
                # 每 ≤150ms 顺路增量下发一批轨迹事件（节点起止实时可达前端）
                last_drain = time.monotonic()
                while not fut.done():
                    if time.monotonic() - last_drain > 0.15:
                        drain_trace()
                        last_drain = time.monotonic()
                    try:
                        kind, text = q.get(timeout=0.2)
                    except queue.Empty:
                        # 空闲心跳：本轮无 token 可发时，超过阈值补一行 SSE 注释，
                        # 保持字节流动，避免被中间设备的空闲超时切断长任务流。
                        if time.monotonic() - last_write > _HEARTBEAT_S:
                            try:
                                self.wfile.write(b": ping\n\n")
                                self.wfile.flush()
                            except (ConnectionAbortedError, BrokenPipeError,
                                    ConnectionResetError) as e:
                                raise _ClientGone from e
                            last_write = time.monotonic()
                        continue
                    if kind == "token":
                        emit({"type": "token", "content": text})
                    elif kind == "token_reset":
                        emit({"type": "token_reset"})
                    elif kind == "reasoning":
                        emit({"type": "reasoning", "content": text})
                    elif kind == "reasoning_reset":
                        emit({"type": "reasoning_reset"})
                drain_trace()  # 收尾补发（含 run_end），再发 done/pending
                # 兜底：引擎契约要求返回 dict；None 会让下面 result.get 抛 NoneType
                # （2026-09-04 事故：_finalize 被误截断返回 None，前端先看到流式答案再被错误覆盖）
                result = fut.result(timeout=1.0) or {}
                # 幂等性：缓存最终结果
                if request_id:
                    _sse_fut.set_result(result)
                    _cache_request(thread_id, request_id, {"result": result})
            finally:
                _RUNNING.pop(thread_id, None)
            if result.get("pending"):
                emit({"type": "pending", "tool_call": result.get("tool_call") or {}, "task": result.get("task")})
                # WebSocket 推送 HITL 审批请求（所有标签页都能弹审批框）
                try:
                    from app.ws_manager import bus
                    bus.publish("hitl", {"thread_id": thread_id, "tool_call": result.get("tool_call") or {}, "task": result.get("task"), "ts": time.time()})
                except Exception:
                    pass
            else:
                emit({"type": "done",
                      "reply": result.get("reply"),  # 权威最终回复（流式累积只是展示）
                      "tools_used": result.get("tools_used", []),
                      "tool_calls": result.get("tool_calls", []),  # 逐次调用明细（工具成功率统计）
                      "images": result.get("images", []),  # 本轮工具落盘的图片 URL（前端画廊）
                      "step_count": result.get("step_count"),
                      "degraded": result.get("degraded"),
                      "memories_used": result.get("memories_used", 0),
                      "thinking_logs": result.get("thinking_logs", []),  # 模型深度思考过程（前端折叠展示）
                      "skills_used": result.get("skills_used", []),  # 机制徽标：技能命中
                      "engine_warns": result.get("engine_warns", []),  # 机制徽标：引擎提醒
                      "plan": result.get("plan", []),  # T5 计划卡片（planner 产物 + 完成勾）
                      "a2a_delegations": result.get("a2a_delegations", [])})  # A2A 远程协作对话（前端内联展开）
        except _ClientGone:
            # 客户端提前断开：无人接收，等价于用户主动停止——取消正在运行的 agent 任务，
            # 避免空转烧 LLM 配额/占用资源（2026-09-02 架构修复）。连接已断，不再写响应。
            if fut is not None and not fut.done():
                fut.cancel()
            # 幂等性：设置 future 为已取消，避免等待的重复请求永远挂起
            if request_id and not _sse_fut.done():
                _sse_fut.cancel()
                _cache_request(thread_id, request_id, {"result": {"reply": "", "stopped": True, "cached": True}})
        except (concurrent.futures.CancelledError, asyncio.CancelledError):
            # 用户点击"停止"：取消当前运行，连接正常结束（done + stopped 标记）
            emit({"type": "done", "stopped": True})
            # 幂等性：设置 future 结果
            if request_id and not _sse_fut.done():
                _sse_fut.set_result({"reply": "", "stopped": True})
                _cache_request(thread_id, request_id, {"result": {"reply": "", "stopped": True, "cached": True}})
        except Exception as exc:  # noqa: BLE001
            # 全栈落盘：只发 str(exc) 曾让根因无法定位（2026-09-04）
            _tb = traceback.format_exc()
            print(f"[sse-error:{thread_id[-8:]}] {type(exc).__name__}: {exc}\n{_tb}", flush=True)
            emit({"type": "error", "error": str(exc)})
            # 幂等性：设置 future 异常，避免等待的重复请求永远挂起
            if request_id and not _sse_fut.done():
                _sse_fut.set_exception(exc)
                _cache_request(thread_id, request_id, {"result": {"reply": "", "error": str(exc), "cached": True}})

    def _sse_a2a(self, body: dict, executor) -> None:
        """A2A 1.0 SendMessage 的 SSE 流式响应（Task 状态帧实时下发）。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        rpc_id = body.get("id", "1")
        params = body.get("params") or {}

        def emit(payload: dict) -> None:
            self.wfile.write(_sse_frame(payload))
            self.wfile.flush()

        message_send(params, executor=executor, on_event=emit, id_=rpc_id)

    def _sse_subscribe(self, body: dict) -> None:
        """SubscribeToTask 的 SSE 长订阅：推送 task 状态变化帧，终态或超时结束。

        轮询实现（不动任务状态流）：每 0.5s 读一次任务快照，状态变化推一帧
        ``data: {"type":"task","task":{...}}``（与 SendMessage SSE 帧格式一致），
        终态（completed/failed/canceled/rejected）推终帧后断开；无变化超时（120s）也断开。
        """
        from app.a2a_server import read_task

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        rpc_id = body.get("id", "1")
        params = body.get("params") or {}
        task_id = params.get("id") or params.get("taskId")

        def emit(payload: dict) -> None:
            try:
                self.wfile.write(_sse_frame(payload))
                self.wfile.flush()
            except Exception:  # noqa: BLE001 - 客户端断开
                raise

        if not task_id:
            emit({"jsonrpc": "2.0", "id": rpc_id,
                  "error": {"code": -32602, "message": "缺少 task id"}})
            return
        task = read_task(task_id)
        if task is None:
            emit({"jsonrpc": "2.0", "id": rpc_id,
                  "error": {"code": -32001, "message": f"task {task_id} 不存在"}})
            return

        terminal = {"completed", "failed", "canceled", "rejected"}
        last_state = None
        deadline = time.monotonic() + 120.0
        while True:
            task = read_task(task_id)
            if task is None:
                break
            state = task.get("status", {}).get("state")
            if state != last_state:
                emit({"type": "task", "task": task})
                last_state = state
            if state in terminal:
                break
            if time.monotonic() > deadline:
                break
            # 条件变量等待变更（0.5s 为安全上限）：变更即时唤醒，替代 sleep 盲等
            from app.a2a_server import wait_task_change
            wait_task_change(0.5)

    @staticmethod
    def _flatten_msg(m: dict) -> str:
        """消息 content：纯字符串 或 OpenAI 风格数组 [{type:text},{type:attachment,file}] → 文本。"""
        c = m.get("content")
        if isinstance(c, str):
            return c
        if isinstance(c, list):
            from app import file_ingest
            parts = []
            for item in c:
                if not isinstance(item, dict):
                    continue
                t = item.get("type")
                if t == "text":
                    parts.append(str(item.get("text", "")))
                elif t == "attachment":
                    att = item.get("file") or {}
                    if att:
                        parts.append(file_ingest.attachment_to_prompt(att))
            return "\n".join(parts)
        return ""

    # ---- 静态前端 + SPA 回退 ----
    def _serve_static(self, path: str):
        """静态文件 + SPA 回退（仅客户端路由回退 index.html）。"""
        if path in ("/", "/index.html"):
            file = WEB_DIR / "index.html"
        else:
            file = (WEB_DIR / path.lstrip("/")).resolve()
            if WEB_DIR.resolve() not in file.parents and file != WEB_DIR.resolve():
                self._json(403, {"error": "forbidden"})
                return
            if not file.is_file():
                # SPA 回退：仅当不是 API、不是 /generated 资源、不是 /.well-known，
                # 且末段不含扩展名（即客户端路由，如 /settings、/s/xxx）时才回退 index.html，
                # 避免误吞静态资源与接口，也保留目录穿越防护。
                last_seg = path.rstrip("/").split("/")[-1]
                if (
                    not path.startswith("/api/")
                    and not path.startswith("/generated")
                    and not path.startswith("/.well-known")
                    and "." not in last_seg
                ):
                    file = WEB_DIR / "index.html"
                else:
                    self._json(404, {"error": "not found"})
                    return
        self._send(200, file.read_bytes(), _static_ctype(file), no_cache=True)

    # ---------- 统一路由注册表分发 ----------
    def do_GET(self):
        self._init_request()
        path = self.path.split("?")[0]
        # Web/API 面鉴权：本机免 token；外部需 Bearer <SA_A2A_TOKEN>（/.well-known 发现卡片例外）
        if not self._web_ok() and path not in ("/.well-known/agent-card.json", "/.well-known/agent.json"):
            self._json(401, {"error": "缺少或错误的 Web Token", "hint": "非本机访问需 Authorization: Bearer <SA_A2A_TOKEN>"})
            return
        fn = _GET_ROUTES.get(path)
        if fn is not None:
            fn(self)
            return
        for prefix, fn in _GET_PREFIX:
            if path.startswith(prefix):
                fn(self, path[len(prefix):])
                return
        self._serve_static(path)

    def do_POST(self):
        self._init_request()
        path = self.path.split("?")[0]
        # Web/API 面鉴权：本机免 token；外部需 Bearer <SA_A2A_TOKEN>（A2A RPC 端点自身也再校验一次）
        if not self._web_ok():
            self._json(401, {"error": "缺少或错误的 Web Token", "hint": "非本机访问需 Authorization: Bearer <SA_A2A_TOKEN>"})
            return
        # 检查路径是否在白名单中，或者匹配任何前缀路由
        is_allowed = path in _POST_ALLOWED
        if not is_allowed:
            for prefix, _ in _POST_PREFIX:
                if path.startswith(prefix):
                    is_allowed = True
                    break
        if not is_allowed:
            self._json(404, {"error": "not found"})
            return
        if path == "/api/upload":
            api_files.handle_upload(self)
            return
        # multipart/form-data 请求不解析 JSON body，直接传 None
        ctype = self.headers.get("Content-Type", "")
        is_multipart = "multipart/form-data" in ctype
        if is_multipart:
            body = None
        else:
            try:
                body = self._read_body()
            except ValueError as exc:
                if path in ("/", "/a2a"):
                    # 契约①：A2A RPC 端点的非法 JSON → JSON-RPC parse error envelope（-32700）
                    self._json(200, {"jsonrpc": "2.0", "id": None,
                                     "error": {"code": -32700, "message": f"JSON 解析失败：{exc}"}})
                else:
                    self._json(400, {"error": str(exc)})
                return

        fn = _POST_ROUTES.get(path)
        if fn is not None:
            fn(self, body)
            return
        for prefix, fn in _POST_PREFIX:
            if path.startswith(prefix):
                fn(self, body, path[len(prefix):])
                return
        # 兜底：未知 POST 路径（含原 /api/rules）→ 子 Agent 保存（与原 do_POST 的 else 分支一致）
        api_models.handle_worker_save(self, body)

    def do_DELETE(self):
        self._init_request()
        path = self.path.split("?")[0]
        # Web/API 面鉴权：本机免 token；外部需 Bearer <SA_A2A_TOKEN>
        if not self._web_ok():
            self._json(401, {"error": "缺少或错误的 Web Token", "hint": "非本机访问需 Authorization: Bearer <SA_A2A_TOKEN>"})
            return
        fn = _DELETE_ROUTES.get(path)
        if fn is not None:
            fn(self)
            return
        for prefix, fn in _DELETE_PREFIX:
            if path.startswith(prefix):
                fn(self, path[len(prefix):])
                return
        if path == "/api/workers":
            api_models.handle_worker_delete(self)
            return
        self._json(404, {"error": "not found"})


class _Services:
    """server 共享服务 / 全局状态快照，供外置路由处理器（api_*.py）经 Handler.svc 访问。

    不反向 import app.server，规避 ``python -m app.server`` 下模块名变为 __main__
    导致的二次初始化（双事件循环 / 双 AGENT）。
    """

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
        self.replay_manager = None  # 会话回放管理器（ensure_agent 中初始化）
        # 请求幂等性
        self._REQUEST_CACHE = _REQUEST_CACHE
        self.get_request_id = _get_request_id
        self.get_cached_request = _get_cached_request
        self.cache_request = _cache_request


_SVC = _Services()
Handler.svc = _SVC

# ============================================================================
# 统一路由注册表（method + path -> handler），端点行为与原 if/elif 分发完全一致
# handler 签名：GET/DELETE -> fn(h)；GET/DELETE 前缀 -> fn(h, name)
#              POST -> fn(h, body)；POST 前缀 -> fn(h, body, name)
# ============================================================================

def handle_runtime_logs(handler):
    """GET /api/logs —— 运行时引擎日志环形缓冲（最近 2000 条）。

    查询参数：
      ?level=error|warn|ok|info  按级别过滤
      ?q=keyword                  关键词搜索
      ?limit=N                    返回条数（默认 500，最大 2000）
      ?since=seq                  只返回 seq > since 的增量（前端轮询兜底）
    """
    import urllib.parse as _up
    qs = _up.parse_qs(handler.path.split("?", 1)[1]) if "?" in handler.path else {}
    level = (qs.get("level", [""])[0] or "").lower()
    keyword = (qs.get("q", [""])[0] or "").lower()
    limit = min(int(qs.get("limit", ["500"])[0]), 2000)
    since = int(qs.get("since", ["0"])[0])

    with _RING_LOCK:
        entries = list(_LOG_RING)

    filtered = []
    for ts, text, lvl, seq, fields in entries:
        if seq <= since:
            continue
        if level and lvl != level:
            continue
        if keyword and keyword not in text.lower():
            continue
        filtered.append({"ts": ts, "text": text, "level": lvl, "seq": seq, "f": fields})

    # 取最近 limit 条（保持时间正序）
    if len(filtered) > limit:
        filtered = filtered[-limit:]

    max_seq = entries[-1][3] if entries else 0
    handler._success({"logs": filtered, "total": len(entries), "max_seq": max_seq})


def handle_health_stats(handler):
    """GET /api/health —— 运行健康聚合统计（从日志环 + 系统状态计算）。

    返回：服务状态、模型、日志级别分布、最近错误、慢请求 Top、工具/LLM 统计。
    前端健康面板默认展示此数据，原始日志走 /api/logs。
    """
    import time as _time
    from collections import Counter

    with _RING_LOCK:
        entries = list(_LOG_RING)

    now = _time.time()
    # 只统计最近 1 小时的日志（2000 条环可能跨更久，但按时间窗更准）
    recent = [e for e in entries if now - e[0] < 3600]
    if not recent:
        recent = entries[-200:] if entries else []

    # 1) 级别分布
    level_counts = Counter(e[2] for e in recent)

    # 2) 最近错误（最近 5 条 error/warn）
    recent_errors = []
    for ts, text, lvl, seq, fields in reversed(recent):
        if lvl in ("error", "warn"):
            recent_errors.append({"ts": ts, "text": text[:200], "level": lvl})
            if len(recent_errors) >= 5:
                break

    # 3) 慢请求（[slow] 标记的请求）
    slow_reqs = []
    import re as _re
    _slow_re = _re.compile(r"\[slow\]\s+(\S+)\s+(\d+)ms")
    for ts, text, lvl, seq, fields in reversed(recent):
        m = _slow_re.search(text)
        if m:
            slow_reqs.append({"ts": ts, "path": m.group(1), "ms": int(m.group(2))})
            if len(slow_reqs) >= 5:
                break

    # 4) 工具调用统计（从 fields 提取）
    tool_calls = 0
    tool_fails = 0
    tool_durs = []
    for ts, text, lvl, seq, fields in recent:
        if fields and fields.get("tag") == "tool":
            tool_calls += 1
            if fields.get("ok") is False:
                tool_fails += 1
            if fields.get("dur_ms"):
                tool_durs.append(fields["dur_ms"])

    # 5) LLM 统计
    llm_calls = 0
    total_tokens = 0
    cache_hits = 0
    for ts, text, lvl, seq, fields in recent:
        if fields and fields.get("tag") == "llm":
            llm_calls += 1
            if fields.get("total_tokens"):
                total_tokens += fields["total_tokens"]
            if fields.get("hit_tokens"):
                cache_hits += fields["hit_tokens"]

    # 6) 当前模型（从 settings 文件读，不依赖 agent 实例）
    current_model = "default"
    try:
        from app.models_config import load_models
        mc = load_models()
        current_model = mc.get("default_model", "default")
    except Exception:
        pass

    handler._success({
        "status": "ok",
        "uptime_sec": int(now - _SERVER_START_TIME) if "_SERVER_START_TIME" in globals() else None,
        "current_model": current_model,
        "log_counts": {
            "error": level_counts.get("error", 0),
            "warn": level_counts.get("warn", 0),
            "ok": level_counts.get("ok", 0),
            "info": level_counts.get("info", 0),
            "total": len(recent),
        },
        "recent_errors": recent_errors,
        "slow_requests": slow_reqs,
        "tool_stats": {
            "calls": tool_calls,
            "failures": tool_fails,
            "failure_rate": round(tool_fails / tool_calls * 100, 1) if tool_calls else 0,
            "avg_dur_ms": round(sum(tool_durs) / len(tool_durs)) if tool_durs else 0,
        },
        "llm_stats": {
            "calls": llm_calls,
            "total_tokens": total_tokens,
            "cache_hit_rate": round(cache_hits / total_tokens * 100, 1) if total_tokens else 0,
        },
    })


def serve_artifacts_static(handler, relpath: str):
    """GET /artifacts/<...> —— 静态服务统一产物目录（供 <img src> 预览、未来内嵌预览）。
    仅限 ARTIFACTS_ROOT 子树，带目录穿越防护。"""
    cand = (ARTIFACTS_ROOT / relpath.lstrip("/")).resolve()
    root = ARTIFACTS_ROOT.resolve()
    if cand != root and root not in cand.parents:
        handler._json(403, {"error": "forbidden"})
        return
    if not cand.is_file():
        handler._json(404, {"error": "not found"})
        return
    handler._send(200, cand.read_bytes(), _static_ctype(cand), no_cache=True)


_GET_ROUTES = {
    "/api/health": api_system.handle_health,
    "/api/skills": api_skills.handle_skills_list,
    "/api/plugins": api_skills.handle_plugins_list,
    "/api/mcp": api_mcp.handle_mcp_list,
    "/api/market": api_market.handle_market_list,
    "/api/tasks": api_system.handle_tasks,
    "/api/tools": api_chat.handle_tools,
    "/api/models": api_models.handle_models,
    "/api/models-config": api_models.handle_models_config_get,
    "/api/automations": api_models.handle_automations,
    "/api/settings": api_models.handle_settings_get,
    "/api/workers": api_models.handle_workers_get,
    "/api/image-config": api_models.handle_image_config_get,
    "/api/browse": api_files.handle_browse,
    "/api/trace": api_chat.handle_trace,
    "/api/memory/brief": api_system.handle_memory_brief,
    "/api/memory/scenes": api_system.handle_memory_scenes,
    "/api/artifacts": api_artifacts.handle_list,
    "/api/artifacts/categories": api_artifacts.handle_categories,
    "/api/program": api_chat.handle_program,   # Agent 即编译器：程序注册表 + 路由状态/预览
    "/api/memories": api_system.handle_memories_get,
    "/api/search": api_system.handle_search,
    "/api/feedback": api_system.handle_feedback_get,
    "/api/memory/links": api_system.handle_memory_links_get,
    "/api/sessions": api_sessions.handle_sessions_list,
    "/api/a2a": api_a2a.handle_a2a_directory_get,
    "/api/a2a/inbox": api_a2a.handle_a2a_inbox_get,
    # RAG 检索管理
    "/api/rag/documents": api_chat.handle_rag_documents,
    "/api/rag/search": api_chat.handle_rag_search,
    # 多智能体编排
    "/api/orchestration/agents": api_chat.handle_orchestration_agents,
    "/api/orchestration/modes": api_chat.handle_orchestration_modes,
    "/api/orchestration/history": api_chat.handle_orchestration_history_list,
    # 可观测性 - 会话回放
    "/api/replays": api_system.handle_replays,
    # 评估框架
    "/api/eval/datasets": api_system.handle_eval_datasets,
    "/api/eval/reports": api_system.handle_eval_reports,
    # 性能监控
    "/api/logs": handle_runtime_logs,
    "/api/health": handle_health_stats,
    "/api/performance": api_system.handle_performance_status,
    # 安全合规
    "/api/security/rbac": api_system.handle_security_rbac,
    "/api/durable/tasks": api_system.handle_durable_list_tasks,
    "/api/security/api-keys": api_system.handle_security_api_keys,
    "/api/security/audit": api_system.handle_security_audit,
    # 错误处理
    "/api/errors/categories": api_system.handle_error_categories,
    "/api/errors/codes": api_system.handle_error_codes,
    # 插件管理
    "/api/plugins/manager": api_skills.handle_plugin_manager_list,
    "/.well-known/agent-card.json": api_a2a.handle_agent_card,
    "/.well-known/agent.json": api_a2a.handle_agent_card,  # A2A v1.0.1 canonical 发现路径（与旧路径并存，兼容老 SDK）
    "/a2a": api_a2a.handle_a2a_method_not_allowed,
}
_GET_PREFIX = [
    ("/api/durable/tasks/", api_system.handle_durable_prefix_get),
    ("/api/skills/", api_skills.handle_skill_detail),
    ("/api/artifacts/file/", api_artifacts.handle_file),
    ("/artifacts/", serve_artifacts_static),
    ("/api/replays/", api_system.handle_replay_detail),
    ("/api/rag/documents/", api_chat.handle_rag_doc_prefix_get),
    ("/api/eval/reports/", api_system.handle_eval_report_detail),
    ("/api/orchestration/history/", api_chat.handle_orchestration_history_prefix_get),
]

_POST_ROUTES = {
    "/api/chat": api_chat.handle_chat,
    "/api/resume": api_chat.handle_resume,
    "/api/rollback": api_chat.handle_rollback,
    "/api/stop": api_chat.handle_stop,
    "/api/groups": api_chat.handle_groups,
    "/api/golden/draft": api_chat.handle_golden_draft,
    "/api/golden/draft-action": api_chat.handle_golden_draft_action,
    "/api/memory/brief": api_system.handle_memory_brief_post,
    "/api/memory/brief/regen": api_system.handle_memory_brief_regen,
    "/api/settings": api_models.handle_settings_post,
    "/api/memories": api_system.handle_memories_post,
    "/api/feedback": api_system.handle_feedback_post,
    "/api/memory/synthesize": api_system.handle_synthesize_post,
    "/api/memory/retract": api_system.handle_memory_retract,
    "/api/memory/reinstate": api_system.handle_memory_reinstate,
    "/api/memory/link": api_system.handle_memory_link,
    "/api/memory/rebuild-links": api_system.handle_memory_rebuild_links,
    "/api/sessions": api_sessions.handle_session_save,
    "/api/models-config": api_models.handle_models_config_post,
    "/api/models/discover": api_models.handle_models_discover,
    "/api/models/test": api_models.handle_models_test,
    "/api/image-config": api_models.handle_image_config_post,
    "/api/automations": api_models.handle_automations_post,
    "/api/workers": api_models.handle_worker_save,
    "/api/browse": api_files.handle_browse_post,
    "/api/a2a": api_a2a.handle_a2a_directory_post,
    "/a2a": api_a2a.handle_a2a_rpc,
    "/api/skills": api_skills.handle_skill_create,
    "/api/skills/import": api_skills.handle_skill_import,
    "/api/plugins": api_skills.handle_plugin_import,
    "/api/mcp": api_mcp.handle_mcp_add,
    "/api/mcp/toggle": api_mcp.handle_mcp_toggle,
    "/api/program": api_chat.handle_program_post,   # Agent 即编译器：register/set_routing/route/run
    "/api/market/install": api_market.handle_market_install,
    # RAG 添加文档
    "/api/rag/documents": api_chat.handle_rag_add,
    "/api/rag/upload": api_chat.handle_rag_upload,
    # 多智能体编排运行
    "/api/orchestration/run": api_chat.handle_orchestration_run,
    # 评估运行
    "/api/eval/run": api_system.handle_eval_run,
    "/api/eval/datasets": api_system.handle_eval_dataset_create,
    # 插件管理
    "/api/plugins/manager/enable": api_skills.handle_plugin_manager_enable,
    "/api/plugins/manager/disable": api_skills.handle_plugin_manager_disable,
    "/api/plugins/manager/uninstall": api_skills.handle_plugin_manager_uninstall,
    "/api/plugins/manager/install": api_skills.handle_plugin_manager_install,
    "/api/plugins/manager/update": api_skills.handle_plugin_manager_update,
    "/api/security/audit/cleanup": api_system.handle_security_audit_cleanup,
    # Schema
    "/api/schema/validate": api_system.handle_schema_validate,
    "/api/schema/typescript": api_system.handle_schema_typescript,
    # 错误处理
    "/api/errors/classify": api_system.handle_error_classify,
    # API 密钥管理
    "/api/security/api-keys": api_system.handle_security_api_key_create,
    # Durable Execution
    "/api/durable/tasks": api_system.handle_durable_create_task,
    "/api/durable/recover": api_system.handle_durable_recover,
}
_POST_PREFIX = [
    ("/api/skills/", api_skills.handle_skill_update),
    ("/api/a2a/inbox/", api_a2a.handle_a2a_inbox_post),
    ("/api/rag/documents/", api_chat.handle_rag_doc_prefix_post),
    ("/api/security/api-keys/", api_system.handle_security_api_key_prefix_post),
    ("/api/durable/tasks/", api_system.handle_durable_prefix_post),
]

_DELETE_ROUTES = {
    "/api/a2a": api_a2a.handle_a2a_delete,
    "/api/tasks": api_system.handle_tasks_delete,
    "/api/plugins": api_skills.handle_plugin_delete,
    "/api/mcp": api_mcp.handle_mcp_delete,
    "/api/market": api_market.handle_market_delete,
    "/api/image-config": api_models.handle_image_config_delete,
    "/api/automations": api_models.handle_automations_delete,
    "/api/models-config": api_models.handle_models_config_delete,
    "/api/memories": api_system.handle_memories_delete,
}
_DELETE_PREFIX = [
    ("/api/skills/", api_skills.handle_skill_delete),
    ("/api/sessions/", api_sessions.handle_session_delete),
    ("/api/artifacts/", api_artifacts.handle_delete),
    ("/api/a2a/inbox/", api_a2a.handle_a2a_inbox_delete),
    ("/api/rag/documents/", api_chat.handle_rag_doc_prefix_delete),
    ("/api/security/api-keys/", api_system.handle_security_api_key_delete),
    ("/api/durable/tasks/", api_system.handle_durable_prefix_delete),
    ("/api/orchestration/history/", api_chat.handle_orchestration_history_prefix_delete),
    ("/api/eval/reports/", api_system.handle_eval_reports_prefix_delete),
    ("/api/eval/datasets/", api_system.handle_eval_datasets_prefix_delete),
    ("/api/replays/", api_system.handle_replay_prefix_delete),
]

_POST_ALLOWED = {
    "/api/chat", "/api/resume", "/api/groups", "/api/golden/draft", "/api/golden/draft-action", "/api/memory/brief", "/api/memory/brief/regen", "/api/workers", "/api/settings",
    "/api/automations",
    "/api/memories", "/api/stop", "/api/models-config", "/api/image-config",
    "/api/profile", "/api/memory/synthesize",
    "/api/memory/retract", "/api/memory/reinstate", "/api/memory/link",
    "/api/memory/rebuild-links",
    "/api/models/discover",
    "/api/models/test",
    "/api/sessions", "/api/a2a", "/api/skills", "/api/upload", "/api/browse", "/api/rollback",
    "/api/plugins", "/", "/a2a",
    "/api/mcp", "/api/mcp/toggle",
    "/api/program",   # Agent 即编译器：register/set_routing/route/run（POST 门控白名单）
    "/api/market/install",
    "/api/feedback",
    # 新模块 POST 接口
    "/api/rag/documents",       # RAG 添加文档
    "/api/rag/upload",          # RAG 文件上传
    "/api/orchestration/run",   # 多智能体编排运行
    "/api/eval/run",            # 评估运行
    "/api/eval/datasets",       # 创建评估数据集
    "/api/plugins/manager/enable",     # 插件启用
    "/api/plugins/manager/disable",    # 插件禁用
    "/api/plugins/manager/uninstall",  # 插件卸载
    "/api/schema/validate",            # Schema 校验
    "/api/schema/typescript",          # TypeScript 类型生成
    "/api/errors/classify",            # 错误分类
    "/api/security/api-keys",          # 创建 API 密钥
    "/api/durable/tasks",               # 创建后台任务
    "/api/plugins/manager/install",     # 安装插件
    "/api/plugins/manager/update",      # 更新插件
    "/api/security/audit/cleanup",      # 清理审计日志
    "/api/durable/recover",             # 恢复未完成任务
}


class QuietServer(ThreadingHTTPServer):
    """静默客户端主动断连（不污染日志环）：刷新页面 / 取消请求 / SSE 断开时，
    handler 线程等请求行会收到连接中断——这是客户端行为不是服务端错误。"""

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, BrokenPipeError, ConnectionResetError)):
            return  # 连接中断：客户端已离开，无需 traceback
        super().handle_error(request, client_address)


if __name__ == "__main__":
    print(f"✦ AxiomSynapse Console → http://{HOST}:{PORT}")
    from app.models_config import configured_default_base_url, configured_default_model
    from app.scheduler import AutomationScheduler

    # 模型与其 base_url 都取自 models.json（DEEPSEEK_BASE_URL 现仅用于 /api/chat 降级直连，
    # 与默认模型无关，不宜再显示在横幅上，否则会出现「openrouter 模型 + deepseek 地址」的误导）
    model_line = configured_default_model() or "(未配置 default_model，需在模型配置页设置)"
    base_line = configured_default_base_url() or "-"
    print(f"  model = {model_line} · base = {base_line}")
    print("  Agent 引擎懒启动：首次 /api/chat 时连接 MCP Servers…")
    # 定时任务调度器（对齐 WorkBuddy automation）：守护线程扫描到期任务，
    # 经 run_async 桥接主事件循环执行 AGENT.run（引擎懒启动未完成前自动等待）
    AutomationScheduler(
        get_agent=lambda: AGENT if AGENT_STARTED else None,
        run_async_fn=run_async,
    ).start()
    server = QuietServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
