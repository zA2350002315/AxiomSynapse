"""轮次账本（编译范式的成本分母）。"""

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
        self._seen_usage: Dict[str, object] = {}
        self._seen_tool: Dict[str, object] = {}
        self._seen_warns: Dict[str, int] = {}
        self._seen_usage_fp: Dict[str, str] = {}

    def attach(self, app) -> "GraphLedger":
        if self._app is app:
            return self
        self._app = app
        app.on_node_start(self._on_start)
        app.on_node_end(self._on_end)
        self._init_db()
        return self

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
        _warns_total = len(_pad.get(ENGINE_WARNS_KEY) or [])
        _warns_prev = self._seen_warns.get(tid, 0)
        warns = (_warns_total - _warns_prev if _warns_total >= _warns_prev
                 else _warns_total)
        self._seen_warns[tid] = _warns_total
        usage = self._peek_new(self._seen_usage, tid, _pad.get(LAST_USAGE_KEY),
                               self._seen_usage_fp) or {}
        tool = self._peek_new(self._seen_tool, tid, _pad.get(LAST_TOOL_CALL_KEY)) or {}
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
        """emit-once 消费判定：值对象与 (tid) 上次已见相同 → 本节点无新产出，返回 None。"""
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
        """某 program 每次**运行**的总 token 成本列表，供摊销曲线。"""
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

    def record_compile(self, program_id: str, duration_ms: float,
                       nodes: int = 0, note: str = "") -> None:
        """记录一次程序物化（编译）的墙钟耗时（固定开销分母）。"""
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
        """画摊销曲线：编译一次（固定开销）+ 重跑 vs 默认 loop 每次全价。"""
        execs = self.exec_costs(program_id)
        baseline = self.exec_costs("loop:" + program_id)
        baseline_estimated = False
        if loop_per_run is None:
            if baseline:
                loop_per_run = round(sum(baseline) / len(baseline))
            elif execs:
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
