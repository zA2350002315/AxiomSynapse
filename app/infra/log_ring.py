"""运行日志环：截获 stdout/stderr 的 print，供前端 GET /api/logs 查看。

从 server.py 抽离（2026-09-08），保持变量名/函数名兼容，server.py 直接 import。

内存环形缓冲，最多保留 2000 行；服务重启即清空。
条目 = (ts, text, level, seq, fields)；level 按内容推断（error > warn > ok > info）。
"""
from __future__ import annotations

import queue
import re
import threading
import time
from collections import deque
from typing import Any, Dict, Optional

# ============================================================================
# 全局状态
# ============================================================================

_SERVER_START_TIME = time.time()
_LOG_RING: "deque" = deque(maxlen=2000)
_RING_LOCK = threading.Lock()
_RING_LINE_MAX = 600  # 环内单行截断（完整行仍输出终端；前端要全文走 trace/工具详情）
_LOG_SUBSCRIBERS: Dict[str, "queue.Queue"] = {}  # SSE 订阅者：conn_id -> queue.Queue（实时推送）
_LOG_SEQ = 0  # 全局递增序号（SSE 重连快照去重用）

# ============================================================================
# 正则表达式
# ============================================================================

_LEVEL_ERR = re.compile(r"error|traceback|exception|failed|失败|异常|错误|✗|❌|getaddrinfo", re.I)
_LEVEL_WARN = re.compile(r"warn|warning|告警|警告|⚠|降级|超时|timeout|retry", re.I)
_LEVEL_OK = re.compile(r"✓|✅|完成|就绪|成功|ok\b|已保存|已生成", re.I)

# 结构化解析：从引擎 print 的平面文本里提取可过滤/聚合的字段。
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

# 敏感信息打码：sk-* 密钥 / Bearer 令牌 / XXX_KEY=xxx / Authorization 头
_LOG_SECRET = re.compile(
    r"(sk-[A-Za-z0-9_\-]{6})[A-Za-z0-9_\-]+"
    r"|(Bearer\s+)[A-Za-z0-9._\-]+"
    r"|([A-Za-z0-9_]*KEY\s*[=:]\s*)((?!sk-)[^\s,;]+)"
    r"|([A-Za-z0-9_]*[Tt]oken\s*[=:]\s*)((?!sk-)[^\s,;]+)",
    re.I,
)


# ============================================================================
# 核心函数
# ============================================================================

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
        from app.infra.ws_manager import bus
        bus.publish("logs", {"ts": ts, "text": text, "level": level, "seq": seq, "f": fields})
    except Exception as e:
            import logging
            logging.getLogger(__name__).warning("操作失败: %s", e)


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
                    _ring_append(_mask_log(line))
        return len(s)

    def flush(self):
        try:
            self._orig.flush()
        except Exception as e:
                import logging
                logging.getLogger(__name__).warning("操作失败: %s", e)

    def isatty(self) -> bool:
        return False


# ============================================================================
# 公开接口
# ============================================================================

def init_logging() -> None:
    """初始化日志环：拦截 stdout/stderr。"""
    import sys
    if not isinstance(sys.stdout, _TeeStream):
        sys.stdout = _TeeStream(sys.stdout)
    if not isinstance(sys.stderr, _TeeStream):
        sys.stderr = _TeeStream(sys.stderr)


def get_ring() -> deque:
    """获取日志环（只读快照由调用方复制）。"""
    return _LOG_RING


def get_ring_copy() -> list:
    """获取日志环的副本（线程安全）。"""
    with _RING_LOCK:
        return list(_LOG_RING)


def get_seq() -> int:
    """获取当前日志序号。"""
    return _LOG_SEQ


def get_start_time() -> float:
    """获取服务启动时间。"""
    return _SERVER_START_TIME


def subscribe(conn_id: str, q: Optional["queue.Queue"] = None) -> "queue.Queue":
    """订阅日志实时推送，返回 queue。"""
    if q is None:
        q = queue.Queue(maxsize=500)
    _LOG_SUBSCRIBERS[conn_id] = q
    return q


def unsubscribe(conn_id: str) -> None:
    """取消订阅。"""
    _LOG_SUBSCRIBERS.pop(conn_id, None)


def get_subscriber_count() -> int:
    """获取当前订阅者数量。"""
    return len(_LOG_SUBSCRIBERS)


def mask(text: str) -> str:
    """公开的日志脱敏接口。"""
    return _mask_log(text)
