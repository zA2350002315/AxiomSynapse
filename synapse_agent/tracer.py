"""SynapseAgent · 可观测性：GraphTracer + OTLP/HTTP Span 导出。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections import deque
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Type,
    Union,
)

from .core import SynapseError, SynapseGraph, SynapseState, _now_iso, logger

# ============================================================================
# 敏感信息脱敏（trace 工具参数/结果落盘前打码，防 API key / token 泄露）
# 内存 scratchpad 保持原始（agent 执行不受影响），仅可观测出口（事件/JSONL/OTLP/echo）脱敏
# ============================================================================
_SENSITIVE_KEYS = {
    "key", "keys", "api_key", "apikey", "api-key", "x_api_key", "x-api-key",
    "access_key", "access-key", "auth", "authorization", "bearer",
}
_SENSITIVE_PARTS = ("token", "secret", "password", "passwd", "credential",
                    "authorization", "bearer", "cookie", "private_key")
# 字符串内嵌凭据模式：Bearer <v> / Token=<v> / key=<v> / api_key: <v> 等
_CRED_RE = re.compile(
    r"(?i)(bearer\s+|token\s*[=:]\s*|api[_-]?key\s*[=:]\s*|authorization\s*[=:]\s*)"
    r"([a-z0-9._\-]{8,})"
)


def _is_sensitive_key(key: str) -> bool:
    k = key.strip().lower().replace("-", "_")
    if k in _SENSITIVE_KEYS:
        return True
    return any(part in k for part in _SENSITIVE_PARTS)


def _mask_scalar(v: Any) -> Any:
    if isinstance(v, str):
        s = v
        if len(s) > 12:
            return f"{s[:4]}***{s[-4:]}（{len(s)}字符）"
        return "***"
    return v  # 数字/布尔原样（无泄露面）


def mask_secrets(obj: Any) -> Any:
    """递归脱敏：dict 的敏感键值打码 + 字符串内嵌凭据模式打码；list 递归；其余原样。"""
    if isinstance(obj, dict):
        return {k: (mask_secrets(v) if not _is_sensitive_key(str(k)) else _mask_scalar(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_secrets(v) for v in obj]
    if isinstance(obj, str):
        return _CRED_RE.sub(lambda m: m.group(1) + "***", obj)
    return obj


class _Color:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    CYAN = "\033[36m"
    MAGENTA = "\033[35m"
    GRAY = "\033[90m"


class BaseSpanExporter(ABC):
    """Span 导出抽象：GraphTracer 在节点完成时回调 ``export(span)``。

    实现者可对接 OpenTelemetry Collector / 时序库 / 自定义管道；
    默认不启用（``exporter=None``），启用后导出失败不打断主流程。
    """

    @abstractmethod
    def export(self, span: Dict[str, Any]) -> None:
        """导出单个合并后的节点 Span（含 start/end、latency、usage、tool 快照）。"""

    def shutdown(self) -> None:
        """进程退出前调用，释放资源（默认无操作）。"""


class OtlpHttpExporter(BaseSpanExporter):
    """OTLP/HTTP（JSON 编码）导出器 —— 标准库 urllib 实现，零第三方依赖。

    默认推送到本地 OpenTelemetry Collector 的 otlp-http 端点（4318）。
    注意：部分 collector 默认仅接受 protobuf，需在其配置中启用 JSON 编码
    （``otlphttp: encoding: json``）。
    """

    def __init__(
        self,
        endpoint: str = "http://127.0.0.1:4318/v1/traces",
        service_name: str = "synapse-agent",
        timeout: float = 5.0,
    ) -> None:
        self.endpoint = endpoint
        self.service_name = service_name
        self.timeout = timeout

    def export(self, span: Dict[str, Any]) -> None:
        payload = self._build_batch([span])
        req = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                resp.read()
        except Exception as exc:  # noqa: BLE001 - 遥测失败静默降级
            logger.debug("OTLP export failed: %s", exc)

    def _build_batch(self, spans: List[Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "service.name", "value": {"stringValue": self.service_name}}
                        ]
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": "synapse_agent.tracer"},
                            "spans": [self._span_json(s) for s in spans],
                        }
                    ],
                }
            ]
        }

    @staticmethod
    def _span_json(span: Dict[str, Any]) -> Dict[str, Any]:
        attrs = span.get("attributes", {})
        return {
            "traceId": span["trace_id"],
            "spanId": span["span_id"],
            "name": span["name"],
            "kind": 2,
            "startTimeUnixNano": str(span["start_time_unix_nano"]),
            "endTimeUnixNano": str(span["end_time_unix_nano"]),
            "attributes": [
                {"key": k, "value": {"stringValue": str(v)}} for k, v in attrs.items()
            ],
            "status": {"code": 2 if attrs.get("status") == "error" else 1},
        }


class GraphTracer:
    """基于图钩子的可观测组件：彩色终端轨迹 + JSON Trace + 实时 Token/工具统计 + 可选 OTLP 导出。

    通过 ``attach(app)`` 注册 on_node_start / on_node_end 钩子，并包装 ``run``
    采集 run 级事件；不侵入图内核，可随时增删。

    观测数据约定（由业务节点显式写入 scratchpad，tracer 消费后移除）：
    - ``scratchpad['last_usage']``      LLM 节点写入 ``LLMResult.usage``（token 统计）
    - ``scratchpad['last_tool_call']``  工具节点写入 ``{"name","args","ok","result"/"error"}``（参数快照）

    用法::

        tracer = GraphTracer(
            trace_file="trace.jsonl",
            exporter=OtlpHttpExporter(endpoint="http://127.0.0.1:4318/v1/traces"),
        )
        tracer.attach(app)
        state = await app.run(...)
        print(tracer.to_json())            # 完整 JSON trace（含 usage/tool/latency）
        print(tracer.token_totals("t-1"))  # 该 thread 累计 token
    """

    def __init__(
        self,
        *,
        echo: bool = True,
        color: bool = True,
        out=None,
        trace_file: Optional[Union[str, Path]] = None,
        usage_key: str = "last_usage",
        tool_key: str = "last_tool_call",
        exporter: Optional[BaseSpanExporter] = None,
    ) -> None:
        if os.name == "nt":
            os.system("")  # 启用 Windows 终端 VT 转义（无副作用）
        self.echo = echo
        self.color = color
        self._out = out or sys.stdout
        self._trace_file = Path(trace_file) if trace_file else None
        self.usage_key = usage_key
        self.tool_key = tool_key
        self._exporter = exporter
        # 事件环形缓冲（上限防长跑内存无界增长）：synapses 侧按 _SEEN 去重，
        # 旧事件被挤出后重复喂入也无害——消费方（ingest_events）天然幂等。
        self._events: "deque[Dict[str, Any]]" = deque(maxlen=2000)
        self._started: Dict[tuple, tuple] = {}      # (thread_id, node) -> (monotonic, span_id)
        self._tokens: Dict[str, Dict[str, int]] = {}  # thread_id -> 累计 token
        self._run_ctx: Dict[str, Dict[str, Any]] = {}  # thread_id -> {trace_id, start_ns}
        self._app: Optional[SynapseGraph] = None

    # ---------- 挂载 ----------

    def attach(self, app: SynapseGraph) -> "GraphTracer":
        if self._app is not None:
            raise SynapseError("GraphTracer already attached to a graph")
        self._app = app
        app.on_node_start(self._on_node_start)
        app.on_node_end(self._on_node_end)

        original_run = app.run

        @wraps(original_run)
        async def traced_run(state, *args, **kwargs):
            tid = self._thread_id_of(state)
            # _run_ctx 仅在配置了导出器时有消费方（span 组装）——否则不写，
            # 防 per-thread 字典随长跑无界增长（span 数据只在 export 时读取）
            if self._exporter is not None:
                self._run_ctx[tid] = {
                    "trace_id": secrets.token_hex(16),
                    "start_ns": time.time_ns(),
                }
            self._emit("run_start", thread_id=tid, entry=getattr(app, "_entry_point", None))
            t0 = time.monotonic()
            try:
                result = await original_run(state, *args, **kwargs)
                self._emit(
                    "run_end", thread_id=tid,
                    total_steps=result.step_count,
                    duration_ms=round((time.monotonic() - t0) * 1000, 1),
                    status="ok",
                    tokens=self._token_total(tid),
                )
                return result
            except Exception as exc:
                self._emit(
                    "run_end", thread_id=tid,
                    duration_ms=round((time.monotonic() - t0) * 1000, 1),
                    status="error",
                    error=f"{type(exc).__name__}: {exc}",
                    tokens=self._token_total(tid),
                )
                raise

        app.run = traced_run  # type: ignore[method-assign]
        return self

    def detach(self) -> None:
        """恢复原始 run（钩子由图持有，detach 仅撤销 run 包装）。"""
        if self._app is None:
            return
        self._app.run = self._app.run.__wrapped__  # type: ignore[attr-defined]
        self._app = None

    # ---------- Token 统计 ----------

    def token_totals(self, thread_id: str) -> Dict[str, int]:
        """某 thread 运行累计 token（prompt/completion/total）。"""
        return dict(self._tokens.get(thread_id, {}))

    def _accrue_tokens(self, thread_id: str, usage: Dict[str, Any]) -> None:
        # per-thread 累计表上限（长跑防无界增长；超限淘汰最早一半，纯展示数据）
        if len(self._tokens) > 1024:
            for _k in list(self._tokens)[:512]:
                self._tokens.pop(_k, None)
        acc = self._tokens.setdefault(thread_id, {
            "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
            "cache_hit_tokens": 0, "cache_miss_tokens": 0,
        })
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            acc[key] = acc.get(key, 0) + int(usage.get(key, 0) or 0)
        # DeepSeek 上下文缓存统计（每轮 usage 原样透传）：任务级命中率 = hit/(hit+miss)
        hit = usage.get("prompt_cache_hit_tokens") or (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
        acc["cache_hit_tokens"] += int(hit or 0)
        acc["cache_miss_tokens"] += int(usage.get("prompt_cache_miss_tokens", 0) or 0)

    def _token_total(self, thread_id: str) -> Dict[str, int]:
        return dict(self._tokens.get(thread_id, {}))

    # ---------- 事件采集 ----------

    async def _on_node_start(self, node: str, state: SynapseState) -> None:
        self._started[(state.thread_id, node)] = (time.monotonic(), secrets.token_hex(8))
        self._emit("node_start", thread_id=state.thread_id, node=node, step=state.step_count)

    async def _on_node_end(self, node: str, state: SynapseState) -> None:
        t0, span_id = self._started.pop((state.thread_id, node), (None, None))
        duration = round((time.monotonic() - t0) * 1000, 1) if t0 is not None else None
        status = "error" if state.error else "ok"

        rec: Dict[str, Any] = {
            "event": "node_end", "ts": _now_iso(),
            "thread_id": state.thread_id, "node": node,
            "step": state.step_count, "duration_ms": duration, "status": status,
        }
        # 实时 Token 统计：消费 LLM 节点写入的 usage
        usage = state.scratchpad.pop(self.usage_key, None)
        if usage:
            rec["usage"] = usage
            self._accrue_tokens(state.thread_id, usage)
            # 透传本轮实际使用的模型（graph_runtime llm_node 写入 _last_model），
            # 供前端按真实用量计费，而非事后按 UI 选中模型误算
            _lm = state.scratchpad.get("_last_model")
            if _lm:
                rec["model"] = _lm
        # 工具参数快照：消费工具节点写入的调用信息。
        # **脱敏后进可观测出口**（事件/JSONL/OTLP/echo）；scratchpad 内存保持原始供 agent 使用
        tool = state.scratchpad.pop(self.tool_key, None)
        if tool:
            rec["tool"] = mask_secrets(tool)
        # 节点产出快照（通用）：planner 计划等结构化输出，供前端展示
        detail = state.scratchpad.pop("_node_detail", None)
        if detail:
            rec["detail"] = detail
        # LLM 决策原文（输入预览 / 输出摘要）：供前端节点详情抽屉展示「模型到底看了什么、决定了什么」
        inp = state.scratchpad.pop("last_input", None)
        if inp:
            rec["input"] = inp
        outp = state.scratchpad.pop("last_output", None)
        if outp:
            rec["output"] = outp
        # 机制层异常计数（工具参数解析失败 / 拒绝检测 / 幻觉提醒 / 循环防护等）：
        # _engine_warns 跨节点累积保留于 scratchpad，tracer 只读不删，前端据此做异常脉冲告警
        warns = state.scratchpad.get("_engine_warns")
        if warns:
            rec["warns"] = len(warns)
        self._emit_record(rec)

        # 合并 Span 并交给导出器（OTLP 等）
        if self._exporter is not None and t0 is not None:
            ctx = self._run_ctx.get(state.thread_id, {})
            # 兜底保证 end 严格 > start（Windows 同 tick 分辨率下极快节点可能 start==end）
            end_ns = time.time_ns()
            start_ns = ctx.get("start_ns")
            if start_ns is not None and end_ns <= start_ns:
                end_ns = start_ns + 1
            attrs = {"thread_id": state.thread_id, "step": state.step_count,
                     "status": status, "latency_ms": duration}
            if usage:
                attrs.update({f"usage.{k}": v for k, v in usage.items()})
            if tool:
                masked = rec.get("tool") or tool  # 已脱敏快照（含 args）
                attrs.update({"tool.name": masked.get("name"), "tool.ok": masked.get("ok"),
                              "tool.args": json.dumps(masked.get("args", {}), ensure_ascii=False)})
            self._exporter.export({
                "name": node, "trace_id": ctx.get("trace_id"), "span_id": span_id,
                "start_time_unix_nano": ctx.get("start_ns"),
                # Windows 下 time.time_ns() 存在同 tick 分辨率：极快节点可能 start==end。
                # 导出端兜底保证 end 严格 > start，维持 OTLP Span 时序不变式（end>=start）。
                "end_time_unix_nano": end_ns,
                "attributes": attrs,
            })

    def _emit(self, event: str, **fields: Any) -> None:
        self._emit_record({"event": event, "ts": _now_iso(), **fields})

    def _emit_record(self, record: Dict[str, Any]) -> None:
        self._events.append(record)
        if self._trace_file is not None:
            with open(self._trace_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        if self.echo:
            self._render(record)

    # ---------- 输出 ----------

    @staticmethod
    def _tool_short(tool: Dict[str, Any], max_args: int = 48) -> str:
        name = tool.get("name", "?")
        args = json.dumps(tool.get("args", {}), ensure_ascii=False)
        if len(args) > max_args:
            args = args[:max_args] + "…"
        ok = tool.get("ok")
        if ok is True:
            return f"tool={name}({args}) ✓"
        if ok is False:
            err = str(tool.get("error", "error"))[:40]
            return f"tool={name}({args}) ✗ {err}"
        return f"tool={name}({args})"

    def _render(self, rec: Dict[str, Any]) -> None:
        c = _Color
        cset = c if self.color else type("N", (), {k: "" for k in c.__dict__ if k.isupper()})()
        event = rec["event"]
        tid = rec.get("thread_id", "-")
        if event == "run_start":
            line = f"{cset.MAGENTA}▶ run_start{cset.RESET}  thread={tid} entry={rec.get('entry')}"
        elif event == "run_end":
            ok = rec.get("status") == "ok"
            head = f"{cset.GREEN}■ run_end{cset.RESET}" if ok else f"{cset.RED}■ run_end{cset.RESET}"
            toks = rec.get("tokens") or {}
            tok_str = f" tok={toks.get('prompt_tokens', 0)}+{toks.get('completion_tokens', 0)}={toks.get('total_tokens', 0)}" if toks else ""
            line = (f"{head}  thread={tid} steps={rec.get('total_steps')} "
                    f"{cset.DIM}{rec.get('duration_ms')}ms{cset.RESET}{tok_str} status={rec.get('status')}")
            if rec.get("error"):
                line += f"  {cset.RED}error={rec['error']}{cset.RESET}"
        elif event == "node_start":
            line = (f"{cset.YELLOW}▸ start{cset.RESET}  {cset.CYAN}{rec.get('node',''):<16}{cset.RESET} "
                    f"thread={tid} step={rec.get('step')}")
        elif event == "node_end":
            ok = rec.get("status") == "ok"
            icon, color = ("✓", cset.GREEN) if ok else ("✗", cset.RED)
            usage = rec.get("usage") or {}
            tok = f" {cset.MAGENTA}tok={usage.get('prompt_tokens')}+{usage.get('completion_tokens')}{cset.RESET}" if usage else ""
            tool = f" {cset.CYAN}{self._tool_short(rec['tool'])}{cset.RESET}" if rec.get("tool") else ""
            line = (f"{color}{icon} done{cset.RESET}   {cset.CYAN}{rec.get('node',''):<16}{cset.RESET} "
                    f"thread={tid} step={rec.get('step')} {cset.DIM}{rec.get('duration_ms')}ms{cset.RESET}"
                    f"{tok}{tool} {color}{rec.get('status')}{cset.RESET}")
        else:
            line = f"{cset.GRAY}{json.dumps(rec, ensure_ascii=False)}{cset.RESET}"
        print(line, file=self._out, flush=True)

    def events(self) -> List[Dict[str, Any]]:
        """返回内存中的完整 JSON trace 事件列表（含 usage / tool / duration_ms）。"""
        return list(self._events)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(list(self._events), ensure_ascii=False, indent=indent)

    def write_trace(self, path: Union[str, Path]) -> "GraphTracer":
        """将内存事件导出为 JSONL 文件。"""
        with open(path, "w", encoding="utf-8") as fh:
            for rec in self._events:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return self

    def clear(self) -> None:
        self._events.clear()
        self._started.clear()
        self._tokens.clear()
        self._run_ctx.clear()

    @staticmethod
    def _thread_id_of(state: Any) -> str:
        if isinstance(state, SynapseState):
            return state.thread_id
        if isinstance(state, dict):
            return str(state.get("thread_id", "?"))
        return "?"


__all__ = [
    # 本模块定义的公共符号
    "GraphTracer", "BaseSpanExporter", "OtlpHttpExporter", "mask_secrets",
]


# ============================================================================
# 组装 Demo：用户提问 -> 思考+Tool Call -> 失败 -> Fixer 纠错 -> 重试成功
#             -> 最终回答 -> 保存 Checkpoint -> 打印运行日志
#
# 运行：python synapse_agent.py
# 说明：
#   - 默认使用 ScriptedLLM（离线确定性脚本），保证闭环可复现；
#   - 若希望真实调用 DeepSeek，设置环境变量 DEEPSEEK_API_KEY 后把
#     DEMO 中的 llm 换成 live_llm 即可（同一 LLMRouter 规范接入）。
