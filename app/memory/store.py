"""记忆模块核心存储（三层记忆：facts / scenes / profile）。"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from synapse_agent.storage import BaseMemoryStore

from .graph_profile import _MemoryGraphProfileMixin
from .schema import (  # noqa: F401 - 兼容导出
    KINDS,
    SCHEMA,
    SOURCES,
    TRUSTED_SOURCES,
    _CAPACITY,
    _DECAY_HALF_LIFE_DAYS,
    _DIRECTIVE_RE,
    _FTS_SYNC,
    _IMPERATIVE_RE,
    _OVERRIDE_RE,
    _PROFILE_FACETS,
    _RETRACT_TTL_DAYS,
    _SCENE_SIM_CUTOFF,
    _SELF_NARRATIVE_RE,
    _TTL_DAYS,
    _now,
    capture_user_directive,
)
from .vectors import _MemoryVectorMixin

class MemoryStore(_MemoryVectorMixin, _MemoryGraphProfileMixin, BaseMemoryStore):
    """三层记忆存储。每操作短连接（SQLite 串行写足够，避免长句柄跨线程问题）。"""

    def __init__(self, path: Optional[str | Path] = None) -> None:
        from app.infra.storage import db_path as _db_path, ensure_schema
        self.path = str(path) if path else str(_db_path("memory"))
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            tables = {r[0] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "facts" not in tables and "memories" in tables:
                logging.getLogger(__name__).warning("旧版 memories 表已保留，未自动删除；新记忆写入 facts")
            ensure_schema(c, "memory", [SCHEMA, _FTS_SYNC])

    @property
    def db_path(self) -> str:
        return self.path

    def connect(self) -> sqlite3.Connection:
        from app.infra.storage import connect as _storage_connect
        return _storage_connect(self.path, row_factory=sqlite3.Row)

    @contextmanager
    def _conn(self):
        conn = self.connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def add(self, kind: str, content: str, importance: int = 3,
            source: str = "agent", mood: Optional[str] = None,
            evidence: Optional[str] = None) -> int:
        """写入一条原子事实。返回 id；空内容/拒收返回 -1。"""
        kind = kind if kind in KINDS else "fact"
        source = source if source in SOURCES else "agent"
        content = (content or "").strip()
        if not content:
            return -1
        if source != "user" and _SELF_NARRATIVE_RE.search(content):
            return -1

        now = _now()
        with self._conn() as c:
            dup = c.execute(
                "SELECT id FROM facts WHERE status='active' AND kind=?"
                " AND LOWER(content)=LOWER(?)", (kind, content)).fetchone()
            if dup:
                c.execute(
                    "UPDATE facts SET score=MIN(score+1.0, 20), last_used=?,"
                    " hit_count=hit_count+1 WHERE id=?", (now, dup[0]))
                return int(dup[0])

            status, conflict_with = "active", None
            if source != "user" and _IMPERATIVE_RE.search(content):
                status = "pending"
            else:
                clash = self._find_conflict(c, kind, content)
                if clash:
                    status, conflict_with = "conflict", clash

            imp = max(1, min(int(importance), 5))
            cur = c.execute(
                "INSERT INTO facts(kind, content, source, evidence, status, importance,"
                " score, hit_count, created_at, last_used, mood, conflict_with)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (kind, content, source, (evidence or "").strip() or None, status,
                 imp, imp + 3.0, 0, now, now, (mood or "").strip() or None,
                 conflict_with))
            new_id = int(cur.lastrowid or -1)
        try:
            fn = getattr(self, "_embed_fn", None)
            if fn and new_id > 0 and source == "user":
                vec = fn(content)
                if vec:
                    with self._conn() as c:
                        c.execute("INSERT OR REPLACE INTO fact_vec VALUES (?,?,?,?)",
                                  (new_id, len(vec), json.dumps(vec), "embed"))
        except Exception:  # noqa: BLE001 - 嵌入失败不影响记忆写入
            pass
        return new_id

    @staticmethod
    def _find_conflict(c: sqlite3.Connection, kind: str, content: str) -> Optional[int]:
        """同 kind 高重合 active 条目（双向 token 覆盖 ≥0.55 即视为语义冲突候选）。"""
        from app.memory.retrieval import relevance
        rows = c.execute(
            "SELECT id, content FROM facts WHERE status='active' AND kind=?"
            " ORDER BY last_used DESC LIMIT 80", (kind,)).fetchall()
        for rid, text in rows:
            if relevance(content, text) >= 0.55 and relevance(text, content) >= 0.55:
                return int(rid)
        return None

    @staticmethod
    def _norm_key(content: str) -> str:
        """归一化键：去空白/标点差异后 hash，容忍措辞微调的重复推断。"""
        import re as _re
        norm = _re.sub(r'[\s，。！？、；：「」『』（）()"\']+', "", (content or "").strip())
        return norm[:200]

    def note_candidate(self, kind: str, content: str, importance: int = 3,
                       evidence: Optional[str] = None) -> int:
        """登记一次 agent 推断。返回值语义："""
        key = self._norm_key(content)
        if not key:
            return 0
        now = time.time()
        count = 0
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id, count FROM learn_candidates WHERE norm_key = ?", (key,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO learn_candidates(norm_key, kind, content, importance,"
                    " evidence, count, first_seen, last_seen) VALUES (?,?,?,?,?,1,?,?)",
                    (key, kind, content, importance, evidence, now, now))
                return -1
            cid, count = row[0], row[1] + 1
            conn.execute("UPDATE learn_candidates SET count=?, last_seen=? WHERE id=?",
                         (count, now, cid))
            conn.execute("UPDATE learn_candidates SET content=?, evidence=? WHERE id=?",
                         (content, evidence, cid))
        mem_id = self.add(kind, content, importance, source="agent",
                          evidence=evidence, mood=None)
        if mem_id > 0:
            with self._conn() as c:
                c.execute("UPDATE facts SET status='pending' WHERE id=? AND source='agent'",
                          (mem_id,))
        with self._conn() as conn:
            conn.execute("DELETE FROM learn_candidates WHERE norm_key=?", (key,))
        return mem_id if mem_id > 0 else -count

    def sweep_candidates(self, ttl_days: int = 14) -> int:
        """过期候选清理（consolidate 调用）：两周未复现的单次推断直接淘汰。"""
        cutoff = time.time() - ttl_days * 86400
        with self._conn() as c:
            cur = c.execute("DELETE FROM learn_candidates WHERE last_seen < ?", (cutoff,))
            return cur.rowcount

    def add_scene(self, thread_id: str, digest: str) -> int:
        """情景层：会话快照（描述性；不含行为指令；零 LLM 成本）。"""
        digest = (digest or "").strip()[:400]
        if not digest:
            return -1
        with self._conn() as c:
            dup = c.execute(
                "SELECT id FROM scenes WHERE thread_id=? AND substr(digest,1,80)=substr(?,1,80)"
                " ORDER BY created_at DESC LIMIT 1", (thread_id, digest)).fetchone()
            if dup:
                return int(dup[0])
            cur = c.execute(
                "INSERT INTO scenes(thread_id, digest, created_at) VALUES (?,?,?)",
                (thread_id, digest, _now()))
            new_id = int(cur.lastrowid or -1)
        try:
            fn = getattr(self, "_embed_fn", None)
            if fn and new_id > 0:
                vec = fn(digest)
                if vec:
                    with self._conn() as c:
                        c.execute("INSERT OR REPLACE INTO scene_vec VALUES (?,?,?,?)",
                                  (new_id, len(vec), json.dumps(vec), "embed"))
        except Exception:  # noqa: BLE001 - 嵌入失败不影响情景落库
            pass
        return new_id

    def list_scenes(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, thread_id, digest, created_at FROM scenes"
                " ORDER BY created_at DESC LIMIT ?", (int(limit),)).fetchall()
        return [{"id": r[0], "thread_id": r[1], "digest": r[2], "created_at": r[3]}
                for r in rows]

    def search_scenes(self, query: str, k: int = 2, min_sim: Optional[float] = None,
                      limit: int = 60) -> List[Dict[str, Any]]:
        """情景语义检索（P1 检索升级，2026-09-05）：query × 近期 scenes 相似度 topk。"""
        q = (query or "").strip()
        if len(q) < 2:
            return []
        cutoff = float(min_sim) if min_sim is not None else _SCENE_SIM_CUTOFF
        if cutoff > 0.0:
            hits = self._scene_vec_hits(q, k=k, min_sim=cutoff, limit=limit)
            if hits:
                return hits
        from app.memory.retrieval import tokenize
        q_toks = tokenize(q)
        if len(q_toks) < 2:
            return []
        try:
            scenes = self.list_scenes(limit=limit)
        except Exception:  # noqa: BLE001 - 情景库异常零注入
            return []
        out: List[Dict[str, Any]] = []
        for s in scenes:
            d = s.get("digest") or ""
            d_toks = tokenize(d)
            if d_toks and len(q_toks & d_toks) >= 2:
                s2 = dict(s)
                s2["sim"] = None
                out.append(s2)
        return out[:max(1, int(k))]

    @staticmethod
    def _decay(score: float, last_used: float) -> float:
        idle_days = max(0.0, (_now() - last_used) / 86400)
        return score * (0.5 ** (idle_days / _DECAY_HALF_LIFE_DAYS))

    def effective_score(self, score: float, last_used: float) -> float:
        """衰减后有效分（M1 时间衰减对外接口）——memory_tidy 等确定性整理工具消费。"""
        return self._decay(score, last_used)

    def brief(self, exclude: Sequence[int] = (), max_items: int = 4,
              max_chars: int = 400) -> str:
        """蒸馏速览（M5，2026-09-04，WorkBuddy MEMORY.md 同款思路）："""
        ex = set(exclude)
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, kind, content, score, last_used FROM facts"
                " WHERE status='active' AND source='user'").fetchall()
        items = [dict(r) for r in rows if r["id"] not in ex]
        items.sort(key=lambda m: self._decay(m["score"], m["last_used"]),
                   reverse=True)
        lines: List[str] = []
        used = 0
        for m in items[:max(0, int(max_items))]:
            line = f"[{m['kind']}] {m['content']}"
            if used + len(line) > max_chars:
                break
            lines.append(line)
            used += len(line)
        return "\n".join(lines)

    def top(self, k: int = 5, sources: Optional[tuple] = None,
            kinds: Optional[tuple] = None, min_score: float = 0.0,
            include_related: int = 0, related_depth: int = 1) -> List[Dict[str, Any]]:
        """注入级读取：衰减排序 + 来源/类型过滤 + 邻接扩展。只回 active。"""
        conds = ["status='active'"]
        args: List[Any] = []
        if sources:
            conds.append("source IN (%s)" % ",".join("?" * len(sources)))
            args.extend(sources)
        else:
            conds.append("source != 'agent'")
        if kinds:
            conds.append("kind IN (%s)" % ",".join("?" * len(kinds)))
            args.extend(kinds)
        if min_score:
            conds.append("score >= ?")
            args.append(float(min_score))
        with self._conn() as c:
            rows = c.execute(
                f"SELECT * FROM facts WHERE {' AND '.join(conds)}", args).fetchall()
        items = [dict(r) for r in rows]
        items.sort(key=lambda m: self._decay(m["score"], m["last_used"]), reverse=True)
        picked = items[:max(0, int(k))]

        if include_related and picked:  # M3 邻接扩展（links 双链，逐层去重）
            seen = {m["id"] for m in picked}
            frontier = [m["id"] for m in picked]
            for _ in range(max(1, int(related_depth))):
                nxt: List[int] = []
                for mid in frontier:
                    for n in self.related(mid, k=include_related,
                                          include_retracted=False):
                        if n["id"] in seen:
                            continue
                        seen.add(n["id"])
                        picked.append(n)
                        nxt.append(n["id"])
                frontier = nxt
        for m in picked:
            m["decay"] = round(self._decay(m["score"], m["last_used"]), 3)
        return picked

    def search(self, query: str, k: int = 5,
               sources: Optional[Sequence[str]] = None,
               kinds: Optional[Sequence[str]] = None,
               include_retracted: bool = False) -> List[Dict[str, Any]]:
        """检索：FTS5 全文 + 语义向量双路 RRF 融合，叠加 M1 时间衰减。"""
        query = (query or "").strip()
        if not query:
            return []
        conds = [] if include_retracted else ["status != 'retracted'"]
        args: List[Any] = []
        if sources:
            conds.append("source IN (%s)" % ",".join("?" * len(sources)))
            args.extend(sources)
        if kinds:
            conds.append("kind IN (%s)" % ",".join("?" * len(kinds)))
            args.extend(kinds)
        where = " AND ".join(conds) if conds else "1=1"

        with self._conn() as c:
            rows = c.execute(
                f"SELECT * FROM facts WHERE {where} ORDER BY last_used DESC"
                " LIMIT 400", args).fetchall()
        items = [dict(r) for r in rows]
        by_id = {r["id"]: r for r in items}

        fts_rank: Dict[int, int] = {}
        try:
            with self._conn() as c:
                frows = c.execute(
                    "SELECT f.id FROM facts_fts ft JOIN facts f ON f.id = ft.rowid"
                    " WHERE facts_fts MATCH ? AND " + where +
                    " ORDER BY bm25(facts_fts) LIMIT 20",
                    [query, *args]).fetchall()
            for rank, r in enumerate(frows, 1):
                fts_rank[int(r[0])] = rank
        except sqlite3.OperationalError:
            pass

        sem_rank: Dict[int, int] = {}
        fn = getattr(self, "_embed_fn", None)
        if fn and query:
            try:
                self._schedule_vec_backfill(facts=True)
                qv_raw = fn(query)
                if qv_raw:
                    import math as _math
                    qv = tuple(float(x) for x in qv_raw)
                    nq = _math.sqrt(sum(a * a for a in qv)) or 1.0
                    qlen = len(qv)
                    with self._conn() as c:
                        vrows = c.execute("SELECT fact_id, vec FROM fact_vec").fetchall()
                    scored = []
                    for fid, blob in vrows:
                        parsed = self._parse_cached_vec("fact", int(fid), blob)
                        if parsed is None:
                            continue
                        vec, nv = parsed
                        if len(vec) != qlen:
                            continue
                        dot = sum(a * b for a, b in zip(qv, vec))
                        scored.append((int(fid), dot / (nq * nv)))
                    scored.sort(key=lambda x: -x[1])
                    for rank, (fid, _s) in enumerate(scored[:20], 1):
                        sem_rank[fid] = rank
            except Exception:  # noqa: BLE001 - 语义路失败自动旁路
                sem_rank = {}

        if not fts_rank and not sem_rank:
            from app.memory.retrieval import relevance
            scored = [(relevance(query, r["content"]), r) for r in items]
            hits = [dict(r) for rel, r in scored if rel > 0]
            hits.sort(key=lambda m: -m["score"])
            return hits[:max(1, int(k))]

        fused: Dict[int, float] = {}
        for fid, rank in fts_rank.items():
            fused[fid] = fused.get(fid, 0.0) + 1.0 / (60 + rank)
        for fid, rank in sem_rank.items():
            fused[fid] = fused.get(fid, 0.0) + 1.0 / (60 + rank)
        missing = [fid for fid in fused if fid not in by_id]
        if missing:
            try:
                ph = ",".join("?" * len(missing))
                with self._conn() as c:
                    extra = c.execute(
                        f"SELECT * FROM facts WHERE id IN ({ph}) AND {where}",
                        [*missing, *args]).fetchall()
                for r in extra:
                    by_id[r["id"]] = r
            except sqlite3.Error:  # noqa: BLE001 - 补查失败按原窗口返回
                pass
        scored2 = []
        for fid, s_ in fused.items():
            r = by_id.get(fid)
            if not r:
                continue
            scored2.append((s_ * self._decay(r["score"], r["last_used"]), r))
        scored2.sort(key=lambda x: -x[0])
        return [dict(r) for _s, r in scored2[:max(1, int(k))]]

    def all(self) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM facts ORDER BY last_used DESC").fetchall()
        return [dict(r) for r in rows]

    def count(self) -> int:
        with self._conn() as c:
            return int(c.execute("SELECT COUNT(*) FROM facts").fetchone()[0])

    def link_count(self) -> int:
        with self._conn() as c:
            return int(c.execute("SELECT COUNT(*) FROM links").fetchone()[0])

    def clear(self) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM facts")
            c.execute("DELETE FROM links")
            c.execute("DELETE FROM scenes")
            c.execute("DELETE FROM fact_vec")
            c.execute("DELETE FROM scene_vec")
            c.execute("DELETE FROM facts_fts")  # FTS 索引同步清理
            c.execute("DELETE FROM profile")
            c.execute("DELETE FROM learn_candidates")
            c.execute("DELETE FROM memdoc")     # 摘要文档同步清理
        try:
            with self._conn() as c:
                c.execute("VACUUM")
        except Exception as e:
                import logging
                logging.getLogger(__name__).warning("操作失败: %s", e)

    def feedback(self, mem_id: int, delta: float = 1.0) -> Optional[float]:
        """score 反馈（used_memories 闭环）。score≤0 自动淘汰。"""
        now = _now()
        with self._conn() as c:
            row = c.execute("SELECT score, status FROM facts WHERE id=?",
                            (mem_id,)).fetchone()
            if not row:
                return None
            new = max(float(row[0]) + float(delta), 0.0)
            status = "retracted" if new <= 0 else row[1]
            c.execute(
                "UPDATE facts SET score=?, last_used=?, hit_count=hit_count+?, status=?"
                " WHERE id=?", (new, now, 1 if delta > 0 else 0, status, mem_id))
            return new

    def _delete_fact_rows(self, c, ids: List[int]) -> int:
        """删除事实行的唯一入口：主表与从表在同一事务内删净。"""
        if not ids:
            return 0
        c.executemany("DELETE FROM fact_vec WHERE fact_id=?", [(i,) for i in ids])
        c.executemany("DELETE FROM links WHERE from_id=? OR to_id=?",
                      [(i, i) for i in ids])
        c.executemany("DELETE FROM facts_fts WHERE rowid=?", [(i,) for i in ids])
        c.executemany("DELETE FROM facts WHERE id=?", [(i,) for i in ids])
        return len(ids)

    def hard_delete(self, mem_id: int) -> bool:
        """物理删除（面板"删除"语义）：连同 M3 双链与向量一起清理。"""
        with self._conn() as c:
            exists = c.execute("SELECT 1 FROM facts WHERE id=?", (mem_id,)).fetchone()
            self._delete_fact_rows(c, [mem_id])
            return bool(exists)

    def idle_user_facts(self, min_idle_days: float = 14.0,
                        kinds: tuple = ("fact",), limit: int = 40) -> List[dict]:
        """闲置的 user 事实（M5.5 归档候选）：按闲置时长升序（最旧的先合并）。"""
        cutoff = _now() - float(min_idle_days) * 86400
        kind_ph = ",".join("?" * len(kinds))
        with self._conn() as c:
            rows = c.execute(
                f"SELECT id, kind, content, score, last_used FROM facts"
                f" WHERE status='active' AND source='user' AND kind IN ({kind_ph})"
                f" AND last_used < ? ORDER BY last_used ASC LIMIT ?",
                (*kinds, cutoff, int(limit))).fetchall()
        return [dict(r) for r in rows]

    def retract(self, mem_id: int, superseded_by: Optional[int] = None) -> bool:
        with self._conn() as c:
            cur = c.execute(
                "UPDATE facts SET status='retracted', superseded_by=? WHERE id=?",
                (superseded_by, mem_id))
            return cur.rowcount > 0

    def reinstate(self, mem_id: int) -> bool:
        with self._conn() as c:
            cur = c.execute(
                "UPDATE facts SET status='active', superseded_by=NULL"
                " WHERE id=? AND status != 'active'", (mem_id,))
            return cur.rowcount > 0

    def confirm_pending(self, mem_id: int) -> bool:
        """面板确认 pending 记忆（句式过滤器的待确认项转正）。"""
        with self._conn() as c:
            cur = c.execute(
                "UPDATE facts SET status='active' WHERE id=? AND status='pending'",
                (mem_id,))
            return cur.rowcount > 0

