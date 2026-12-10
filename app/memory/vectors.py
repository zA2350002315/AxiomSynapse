"""记忆语义向量索引与自愈补嵌操作（供 MemoryStore 组合使用）。"""
from __future__ import annotations

import json
import math
from typing import Any, Dict, List


class _MemoryVectorMixin:
    def _scene_vec_hits(self, query: str, k: int, min_sim: float,
                        limit: int) -> List[Dict[str, Any]]:
        """语义路命中：scenes JOIN scene_vec 余弦 topk（静默失败回落调用方）。"""
        fn = getattr(self, "_embed_fn", None)
        if not fn:
            return []
        try:
            self._ensure_scene_vecs(limit=10)
            qv = fn(query)
            if not qv:
                return []
            import math as _math
            with self._conn() as c:
                rows = c.execute(
                    "SELECT s.id, s.thread_id, s.digest, s.created_at, v.vec"
                    " FROM scenes s JOIN scene_vec v ON v.scene_id = s.id"
                    " ORDER BY s.created_at DESC LIMIT ?", (int(limit),)).fetchall()
            scored = []
            for r in rows:
                try:
                    vec = json.loads(r["vec"])
                except Exception:  # noqa: BLE001
                    continue
                if len(vec) != len(qv):
                    continue
                dot = sum(a * b for a, b in zip(qv, vec))
                nq = _math.sqrt(sum(a * a for a in qv)) or 1.0
                nv = _math.sqrt(sum(b * b for b in vec)) or 1.0
                sim = dot / (nq * nv)
                if sim >= min_sim:
                    scored.append((sim, r))
            scored.sort(key=lambda x: -x[0])
            return [{"id": r["id"], "thread_id": r["thread_id"],
                     "digest": r["digest"], "created_at": r["created_at"],
                     "sim": round(sim, 3)} for sim, r in scored[:max(1, int(k))]]
        except Exception:  # noqa: BLE001 - 语义失败回落 2-gram
            return []


    def set_embed_fn(self, fn) -> None:
        """注入嵌入函数（引擎装配时调用）：fn(text)->list[float]|None。"""
        self._embed_fn = fn

    def _ensure_vecs(self, limit: int = 3) -> None:
        """自愈：为缺向量的 active user 事实补嵌（每次检索顺带 ≤10 条）。"""
        fn = getattr(self, "_embed_fn", None)
        if not fn:
            return
        try:
            with self._conn() as c:
                missing = c.execute(
                    "SELECT f.id, f.content FROM facts f"
                    " LEFT JOIN fact_vec v ON v.fact_id = f.id"
                    " WHERE v.fact_id IS NULL AND f.status='active'"
                    " AND f.source='user' LIMIT ?", (int(limit),)).fetchall()
            for r in missing:
                try:
                    vec = fn(r["content"])
                    if vec:
                        with self._conn() as c:
                            c.execute(
                                "INSERT OR REPLACE INTO fact_vec VALUES (?,?,?,?)",
                                (r["id"], len(vec), json.dumps(vec), "embed"))
                except Exception:  # noqa: BLE001 - 单条失败继续
                    continue
        except Exception:  # noqa: BLE001 - 自愈失败不影响检索
            pass

    def _ensure_scene_vecs(self, limit: int = 10) -> None:
        """自愈：为缺向量的 scenes 补嵌（检索顺带 ≤limit 条；warmup 全量则传大数）。"""
        fn = getattr(self, "_embed_fn", None)
        if not fn:
            return
        try:
            with self._conn() as c:
                missing = c.execute(
                    "SELECT s.id, s.digest FROM scenes s"
                    " LEFT JOIN scene_vec v ON v.scene_id = s.id"
                    " WHERE v.scene_id IS NULL ORDER BY s.created_at DESC LIMIT ?",
                    (int(limit),)).fetchall()
            for r in missing:
                try:
                    vec = fn(r["digest"])
                    if vec:
                        with self._conn() as c:
                            c.execute(
                                "INSERT OR REPLACE INTO scene_vec VALUES (?,?,?,?)",
                                (r["id"], len(vec), json.dumps(vec), "embed"))
                except Exception:  # noqa: BLE001 - 单条失败继续
                    continue
        except Exception:  # noqa: BLE001 - 自愈失败不影响检索
            pass

    def warmup_vectors(self) -> Dict[str, int]:
        """存量向量预热（装配后台线程调）：facts + scenes 缺向量条目全量补嵌。

        检索时 _ensure_vecs/_ensure_scene_vecs 每轮只补 ≤10 条，766 条 scenes 需
        数十轮才补完——预热一次到位，返回 {facts, scenes} 各补条数。
        """
        fn = getattr(self, "_embed_fn", None)
        if not fn:
            return {"facts": 0, "scenes": 0}
        out: Dict[str, int] = {}
        # 每轮补 10 条直到无缺失；一轮无进展（embed 失败）即停，避免空转
        for key, ensure, vt, st, fk in (
                ("facts", self._ensure_vecs, "fact_vec", "facts", "fact_id"),
                ("scenes", self._ensure_scene_vecs, "scene_vec", "scenes", "scene_id")):
            initial = self._count_missing_vecs(vt, st, fk)
            missing = initial
            while missing > 0:
                ensure(limit=10)
                nxt = self._count_missing_vecs(vt, st, fk)
                if nxt >= missing:  # embed 单批全失败，别死循环
                    break
                missing = nxt
            out[key] = initial - missing  # 实际补成条数（embed down 时可能 < initial）
        return out

    def _count_missing_vecs(self, vec_table: str, src_table: str, fk_col: str) -> int:
        """缺向量条数统计（warmup 进度判据：补完即停）。"""
        try:
            with self._conn() as c:
                n = c.execute(
                    f"SELECT COUNT(*) FROM {src_table} s"
                    f" LEFT JOIN {vec_table} v ON v.{fk_col} = s.id"
                    f" WHERE v.{fk_col} IS NULL").fetchone()[0]
                return int(n or 0)
        except Exception:  # noqa: BLE001
            return 0

