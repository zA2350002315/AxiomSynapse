"""轮次账本（编译范式的成本分母）。

把 ``GraphTracer`` 每节点抛出的原始信号（token / 模型 / 机制层告警 /
工具调用）**持久化进 SQLite**，并按「每机制一行」归因。这是「编译产物第 N
次执行成本 vs loop 跑 N 次成本」摊销曲线的唯一数据来源——没有它，范式
的「编译更便宜」只是一句口号。

设计纪律（对齐项目约定）：
- 纯观测、fail-safe：任何 DB 异常都吞掉并打 warning，**绝不**冒泡进 agent 主流程。
- 零侵入：仅通过 ``app.on_node_start/on_node_end`` 钩子订阅，不改 graph_runtime /
  agent_engine 的运行逻辑（只在 build_graph 里多挂一个钩子）。
- 幂等友好：事件环形缓冲被挤出后重复喂入无害（本模块消费天然幂等）。
"""

from __future__ import annotations

import asyncio
from app.services.state_schema import sp
import os
import sqlite3
import threading
import time
import json
from pathlib import Path
from synapse_agent.keys import ENGINE_WARNS_KEY, LAST_MODEL_KEY, LAST_TOOL_CALL_KEY, LAST_USAGE_KEY
from typing import Any, Dict, List, Optional, Tuple

logger = __import__("logging").getLogger("synapse.ledger")

from app.infra.storage import db_path as _db_path

_DEFAULT_DB = str(_db_path("ledger"))


def _kind_of(node: str) -> str:
    n = (node or "").lower()
    if "llm" in n or n in ("planner_node", "reflect_node", "route_llm"):
        return "llm"
    if "tool" in n or n in ("route_tool",):
        return "tool"
    if "verify" in n or n in ("route_verify",):
        return "verify"
    if "approval" in n or "hitl" in n or n in ("route_approval",):
        return "hitl"
    if "fan" in n or "parallel" in n:
        return "fan"
    if "final" in n or "planner" in n:
        return "control"
    return "other"


class GraphLedger:
    """订阅图钩子，把每节点成本事件落 SQLite。"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._db = db_path or os.getenv("SA_LEDGER_DB", _DEFAULT_DB)
        self._lock = threading.Lock()
        self._starts: Dict[Tuple[str, str], List[float]] = {}
        self._app = None
        self._initialized = False
        # emit-once：已计入账本的 usage/tool 值对象引用（按 thread_id 记）。
        # 读不删——usage/tool 留在 scratchpad 供路由在 end 钩子之后消费
        # （core.py:_route 依赖 last_tool_call 判定 verify 门，pop 会静默旁路）。
        # 但每个 node_end 都裸读会把同一份 llm usage 在 tool/final 节点重复记一遍
        # （双记：判决实验实测 34.7k vs 实际 17.4k，恰好 2 倍）——值对象未变即
        # 视为本节点无新产出，token 记 0（对齐 tracer._consume 的 emit-once 语义）。
        self._seen_usage: Dict[str, object] = {}
        self._seen_tool: Dict[str, object] = {}
        # (tid) -> 已计入账本的 mechanism_warns 累计条数。ENGINE_WARNS_KEY 只在 run
        # 开始清理、不在节点间清理，若每行裸记 len() 则同一批告警会在后续每个节点
        # 被重复计一次（summarize 按行求和 → 3 条告警分布在多节点被加成 5、6 条）。
        self._seen_warns: Dict[str, int] = {}
        # (tid) -> usage 内容指纹：部分路径会把 last_usage 替换成同内容副本（引用
        # 变数据没变），引用判重失效 → tool/final 节点把残留 usage 重复记账（双记，
        # 与 tracer._consume 同根因，实测 trace 事件 tool 节点带上一 llm 的 usage）
        self._seen_usage_fp: Dict[str, str] = {}

    # ---------- 挂载（与 GraphTracer.attach 同范式）----------

    def attach(self, app) -> "GraphLedger":
        # 同 app 已挂过则跳过（防 build_graph 重复调用时重复注册钩子）；
        # 不同 app（图重建）则重新挂载到新图。
        if self._app is app:
            return self
        self._app = app
        app.on_node_start(self._on_start)
        app.on_node_end(self._on_end)
        self._init_db()
        return self

    # ---------- 钩子 ----------

    async def _on_start(self, node: str, state) -> None:
        tid = getattr(state, "thread_id", "?")
        self._starts.setdefault((tid, node), []).append(time.monotonic())

    async def _on_end(self, node: str, state) -> None:
        tid = getattr(state, "thread_id", "?")
        t0_list = self._starts.get((tid, node))
        t0 = t0_list.pop() if t0_list else None
        duration = round((time.monotonic() - t0) * 1000, 1) if t0 is not None else None

        _pad = getattr(state, "scratchpad", {}) or {}
        meta = getattr(state, "meta", {}) or {}
        status = "error" if getattr(state, "error", None) else "ok"
        model = _pad.get(LAST_MODEL_KEY)
        # mechanism_warns 记**本节点增量**而非累计长度：ENGINE_WARNS_KEY 跨节点累积，
        # 裸记 len() 会让同一批告警在后续每个节点被重复计一次（summarize 按行求和 →
        # 3 条告警分布在多节点被加成 5、6 条）。与 usage/tool 同款 emit-once 语义；
        # 累计值回退（run 开始清空列表）视为新一轮，此时全部计入。
        _warns_total = len(_pad.get(ENGINE_WARNS_KEY) or [])
        _warns_prev = self._seen_warns.get(tid, 0)
        warns = (_warns_total - _warns_prev if _warns_total >= _warns_prev
                 else _warns_total)
        self._seen_warns[tid] = _warns_total
        # emit-once：usage/tool 只在本节点「新写入」时才记入本行，否则记 0/None——
        # 防上一 llm 节点的 usage 在后续 tool/final 节点 end 被重复计入（双记 bug）。
        # usage 走内容判重（by_content=True，副本替换防不住引用判重）；tool 走引用判重
        usage = self._peek_new(self._seen_usage, tid, _pad.get(LAST_USAGE_KEY),
                               self._seen_usage_fp) or {}
        tool = self._peek_new(self._seen_tool, tid, _pad.get(LAST_TOOL_CALL_KEY)) or {}
        # program_id 优先取运行期注入的 scratchpad 标记（Agent 即编译器物化运行 /
        # baseline 运行都会打），回落 meta / tid。SynapseState 无 meta 字段，故主路径靠 scratchpad。
        program_id = _pad.get("_program_id") or meta.get("program_id") or tid

        row = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
            "thread_id": tid,
            "program_id": program_id,
            "node": node,
            "kind": _kind_of(node),
            "status": status,
            "model": model,
            "duration_ms": duration,
            "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
            "total_tokens": int(usage.get("total_tokens", 0) or 0),
            "cache_hit_tokens": int(
                (usage.get("prompt_cache_hit_tokens")
                 or (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                 or 0) or 0),
            "mechanism_warns": warns,
            "tool_name": tool.get("name"),
            "tool_ok": (1 if tool.get("ok") is True else (0 if tool.get("ok") is False else None)),
            "step": getattr(state, "step_count", None),
        }
        await asyncio.to_thread(self._write, row)

    # ---------- 持久化（fail-safe）----------

    def _init_db(self) -> None:
        if self._initialized:
            return
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.execute(
                    """CREATE TABLE IF NOT EXISTS ledger_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts TEXT, thread_id TEXT, program_id TEXT, node TEXT,
                        kind TEXT, status TEXT, model TEXT, duration_ms REAL,
                        prompt_tokens INT, completion_tokens INT, total_tokens INT,
                        cache_hit_tokens INT, mechanism_warns INT,
                        tool_name TEXT, tool_ok INT, step INT
                    )"""
                )
                c.execute(
                    "CREATE INDEX IF NOT EXISTS idx_ledger_prog ON ledger_events(program_id)"
                )
                c.execute(
                    "CREATE INDEX IF NOT EXISTS idx_ledger_thread ON ledger_events(thread_id)"
                )
                c.execute(
                    """CREATE TABLE IF NOT EXISTS ledger_compiles (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts TEXT, program_id TEXT,
                        duration_ms REAL, nodes INT,
                        note TEXT
                    )"""
                )
                c.execute(
                    "CREATE INDEX IF NOT EXISTS idx_compile_prog ON ledger_compiles(program_id)"
                )
            self._initialized = True
        except Exception as exc:  # noqa: BLE001 - 观测层故障绝不影响主流程
            logger.warning("[ledger] init failed (non-fatal): %s", exc)

    def _peek_new(self, seen: Dict[str, object], tid: str, val: Any,
                  seen_fp: Optional[Dict[str, str]] = None) -> Any:
        """emit-once 消费判定：值对象与 (tid) 上次已见相同 → 本节点无新产出，返回 None。

        只比较**对象引用**（对齐 tracer._consume）：节点写入的是每次 LLM 调用新建的
        usage/tool dict，引用变化即代表新产出；不销毁 scratchpad 键（路由/checkpoint
        在 end 钩子之后仍要读）。seen 表按 thread 有界增长（同 thread 只保留最新
        对象引用），无需额外清理。

        传入 ``seen_fp``（usage 专用）时升级为**内容指纹**判重：last_usage 会被
        替换成同内容副本的路径上，引用判重失效会让 tool/final 节点把残留 usage
        重复记账（双记费用/命中分母），数值不变即视为同一次调用只记一次。
        """
        if val is None:
            return None
        if seen_fp is not None:
            try:
                fp = json.dumps(val, sort_keys=True, ensure_ascii=False, default=str)
            except Exception:  # noqa: BLE001 - 指纹失败降级引用判重
                fp = repr(val)
            if seen_fp.get(tid) == fp:
                return None
            seen_fp[tid] = fp
            return val
        if seen.get(tid) is val:
            return None
        seen[tid] = val
        return val

    def _write(self, row: Dict[str, Any]) -> None:
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.execute(
                    """INSERT INTO ledger_events (
                        ts, thread_id, program_id, node, kind, status, model,
                        duration_ms, prompt_tokens, completion_tokens, total_tokens,
                        cache_hit_tokens, mechanism_warns, tool_name, tool_ok, step
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        row["ts"], row["thread_id"], row["program_id"], row["node"],
                        row["kind"], row["status"], row["model"], row["duration_ms"],
                        row["prompt_tokens"], row["completion_tokens"], row["total_tokens"],
                        row["cache_hit_tokens"], row["mechanism_warns"],
                        row["tool_name"], row["tool_ok"], row["step"],
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ledger] write failed (non-fatal): %s", exc)

    # ---------- 查询 / 汇总（供摊销曲线）----------

    def query(self, program_id: Optional[str] = None,
              thread_id: Optional[str] = None, limit: int = 1000) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM ledger_events WHERE 1=1"
        args: List[Any] = []
        if program_id:
            sql += " AND program_id=?"
            args.append(program_id)
        if thread_id:
            sql += " AND thread_id=?"
            args.append(thread_id)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.row_factory = sqlite3.Row
                return [dict(r) for r in c.execute(sql, args)]
        except Exception:  # noqa: BLE001
            return []

    def summarize(self, thread_id: str) -> Dict[str, Any]:
        rows = self.query(thread_id=thread_id, limit=10000)
        llm_rounds = sum(1 for r in rows if r["kind"] == "llm")
        return {
            "thread_id": thread_id,
            "node_events": len(rows),
            "llm_rounds": llm_rounds,
            "total_tokens": sum(r["total_tokens"] for r in rows),
            "completion_tokens": sum(r["completion_tokens"] for r in rows),
            "cache_hit_tokens": sum(r["cache_hit_tokens"] for r in rows),
            "mechanism_warns": sum(r["mechanism_warns"] for r in rows),
            "tool_calls": sum(1 for r in rows if r["kind"] == "tool"),
            "duration_ms": sum(r["duration_ms"] or 0 for r in rows),
            "status": ("error" if any(r["status"] == "error" for r in rows) else "ok"),
        }

    def exec_costs(self, program_id: str) -> List[int]:
        """某 program 每次**运行**的总 token 成本列表，供摊销曲线。

        2026-09-06 修复：原实现 ``GROUP BY thread_id`` —— 同一 thread 先后跑同一
        program 多次会被合并成一次，摊销曲线的「第 N 次执行成本」序列失真（多次
        运行被摊成一次，曲线偏乐观、掩盖真实摊销速度）。改为按 run 切分：

        判据 = 线程内 ``step_count`` 回退（step 单调递增，新一轮从 0/1 重启）。
        选择分段而非新增 run_id 列：无需 schema 迁移，且历史数据（无 run_id）
        同样可回溯切分；step 全为 NULL 时自然退化为按 thread 分段（等价旧行为）。
        """
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                rows = c.execute(
                    "SELECT thread_id, step, total_tokens FROM ledger_events "
                    "WHERE program_id=? ORDER BY id",
                    (program_id,),
                ).fetchall()
        except Exception:  # noqa: BLE001
            return []
        runs: List[int] = []
        cur_tid: Optional[str] = None
        cur_step: Optional[int] = None
        cur_sum = 0
        for tid, step, tok in rows:
            step_val = int(step) if step is not None else None
            new_run = (tid != cur_tid) or (
                cur_step is not None and step_val is not None and step_val < cur_step)
            if new_run:
                if cur_tid is not None:
                    runs.append(cur_sum)
                cur_tid, cur_sum = tid, 0
            cur_sum += int(tok or 0)
            if step_val is not None:
                cur_step = step_val
        if cur_tid is not None:
            runs.append(cur_sum)
        return runs

    # ---------- 编译成本（物化一次的固定开销）----------

    def record_compile(self, program_id: str, duration_ms: float,
                       nodes: int = 0, note: str = "") -> None:
        """记录一次程序物化（编译）的墙钟耗时（固定开销分母）。

        物化是纯 Python（to_graph_spec + build_graph），不烧 token；故 compile
        的「token 成本」恒为 0，这里记录的是**墙钟 ms** 供观测，token 维度由
        调用方在 amortize 时显式传入（如作者化该程序的 LLM 成本）。两者单位不同，
        分别呈现，不混算。
        """
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                c.execute(
                    """INSERT INTO ledger_compiles (ts, program_id, duration_ms, nodes, note)
                       VALUES (?,?,?,?,?)""",
                    (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
                     program_id, round(float(duration_ms), 3), int(nodes), note),
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ledger] compile write failed (non-fatal): %s", exc)

    def compile_cost(self, program_id: str) -> Optional[float]:
        """最近一次物化的墙钟 ms（观测用）；无记录返回 None。"""
        try:
            with self._lock, sqlite3.connect(self._db) as c:
                row = c.execute(
                    "SELECT duration_ms FROM ledger_compiles WHERE program_id=? "
                    "ORDER BY id DESC LIMIT 1", (program_id,)
                ).fetchone()
            return float(row[0]) if row else None
        except Exception:  # noqa: BLE001
            return None

    def amortize(self, program_id: str, compile_cost: int = 0,
                 runs: int = 10, loop_per_run: Optional[int] = None) -> Dict[str, Any]:
        """画摊销曲线：编译一次（固定开销）+ 重跑 vs 默认 loop 每次全价。

        返回两条序列，调用方直接画：
        - program_cumulative[i] = compile_cost + Σ exec_cost(前 i 次程序运行)
        - loop_cumulative[i]    = loop_per_run * i

        关键修正：``loop_per_run`` 必须是**同任务的默认 loop 成本**（真摊销分母），
        不能是程序自身运行成本。优先取 ``exec_costs("loop:" + program_id)`` 的均值
        （由 baseline 运行记录）；缺省才回退到程序自身均值并标 ``baseline_estimated=True``
        （此时曲线无意义，仅占位）。``compile_cost`` 默认 0：物化是纯 Python、零 token，
        真实编译 token 成本（如作者化该程序的 LLM 开销）由调用方显式传入。
        """
        execs = self.exec_costs(program_id)
        # 真实默认 loop baseline：同任务经默认 loop 跑出的成本（tag 为 "loop:<pid>"）
        baseline = self.exec_costs("loop:" + program_id)
        baseline_estimated = False
        if loop_per_run is None:
            if baseline:
                loop_per_run = round(sum(baseline) / len(baseline))
            elif execs:
                # 退化：无 loop baseline，用程序自身均值占位（标脏，曲线不可信）
                loop_per_run = round(sum(execs) / len(execs))
                baseline_estimated = True
            else:
                loop_per_run = 0
        prog_curve, loop_curve = [], []
        acc = int(compile_cost)
        for i in range(1, runs + 1):
            if i - 1 < len(execs):
                acc += execs[i - 1]
            prog_curve.append(acc)
            loop_curve.append(loop_per_run * i)
        cross = None
        for i in range(runs):
            if prog_curve[i] <= loop_curve[i]:
                cross = i + 1
                break
        compile_ms = self.compile_cost(program_id)
        return {
            "program_id": program_id,
            "compile_cost": int(compile_cost),
            "compile_ms": compile_ms,
            "loop_per_run_est": loop_per_run,
            "baseline_estimated": baseline_estimated,
            "recorded_program_runs": len(execs),
            "recorded_loop_runs": len(baseline),
            "program_cumulative": prog_curve,
            "loop_cumulative": loop_curve,
            "crossover_run": cross,
        }

    def prune(self, max_age_days: float = 30.0) -> int:
        """TTL 清理：删超过 max_age_days 的旧账本事件。返回删除条数。"""
        from datetime import datetime, timedelta, timezone
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
        deleted = 0
        try:
            self._init_db()  # 全新库先建表，避免 prune 早于首次记账时报 no such table
            with self._lock, sqlite3.connect(self._db) as c:
                cur = c.execute("DELETE FROM ledger_events WHERE ts < ?", (cutoff,))
                deleted = cur.rowcount
                c.execute("DELETE FROM ledger_compiles WHERE ts < ?", (cutoff,))
            if deleted:
                try:
                    with sqlite3.connect(self._db) as c:
                        c.execute("VACUUM")
                except Exception as e:
                        logger.warning("操作失败: %s", e)
        except Exception as e:
            logger.warning("ledger prune failed: %s", e)
        return deleted
