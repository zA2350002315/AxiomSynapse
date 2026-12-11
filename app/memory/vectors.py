"""记忆语义向量索引与自愈补嵌操作（供 MemoryStore 组合使用）。"""
from __future__ import annotations

import json
import math
import threading
from typing import Any, Dict, List, Optional, Tuple

_VEC_CACHE_MAX = 4096


def _vec_norm(vec: Tuple[float, ...] | List[float]) -> float:
    return math.sqrt(sum(v * v for v in vec)) or 1.0


class _MemoryVectorMixin:
    def _vec_cache_store(self) -> Dict[Tuple[str, int, int], Tuple[Tuple[float, ...], float]]:
        cache = self.__dict__.get("_parsed_vec_cache")
        if cache is None:
            cache = {}
            self.__dict__["_parsed_vec_cache"] = cache
        return cache

    def _parse_cached_vec(self, kind: str, item_id: int, blob: str) -> Optional[Tuple[Tuple[float, ...], float]]:
        cache = self._vec_cache_store()
        key = (kind, int(item_id), len(blob))
        hit = cache.get(key)
        if hit is not None:
            return hit
        try:
            raw = json.loads(blob)
            if not isinstance(raw, list) or not raw:
                return None
            vec = tuple(float(x) for x in raw)
        except Exception:  # noqa: BLE001
            return None
        entry = (vec, _vec_norm(vec))
        if len(cache) >= _VEC_CACHE_MAX:
            # 简单淘汰最旧的 1/4，避免长跑内存膨胀
            for old_k in list(cache)[: _VEC_CACHE_MAX // 4]:
                cache.pop(old_k, None)
        cache[key] = entry
        return entry

    def _invalidate_vec_cache(self, kind: str, ids: List[int]) -> None:
        cache = self.__dict__.get("_parsed_vec_cache")
        if not cache or not ids:
            return
        id_set = {int(i) for i in ids}
        for k in [k for k in cache if k[0] == kind and k[1] in id_set]:
            cache.pop(k, None)

    def _schedule_vec_backfill(self, *, facts: bool = False, scenes: bool = False) -> None:
        """检索热路径非阻塞触发后台补嵌：合并并发请求，不卡住聊天首字响应（TTFT）。"""
        fn = getattr(self, "_embed_fn", None)
        if not fn:
            return
        lock = self.__dict__.get("_vec_backfill_lock")
        if lock is None:
            lock = threading.Lock()
            self.__dict__["_vec_backfill_lock"] = lock
        with lock:
            if self.__dict__.get("_vec_backfill_running"):
                return
            self.__dict__["_vec_backfill_running"] = True

        def _worker() -> None:
            try:
                if facts:
                    self._ensure_vecs(limit=10)
                if scenes:
                    self._ensure_scene_vecs(limit=10)
            except Exception:  # noqa: BLE001
                pass
            finally:
                with lock:
                    self.__dict__["_vec_backfill_running"] = False

        t = threading.Thread(target=_worker, name="memory-vec-backfill", daemon=True)
        t.start()

    def _scene_vec_hits(self, query: str, k: int, min_sim: float,
                        limit: int) -> List[Dict[str, Any]]:
        """语义路命中：scenes JOIN scene_vec 余弦 topk（静默失败回落调用方）。"""
        fn = getattr(self, "_embed_fn", None)
        if not fn:
            return []
        try:
            self._schedule_vec_backfill(scenes=True)
            qv_raw = fn(query)
            if not qv_raw:
                return []
            qv = tuple(float(x) for x in qv_raw)
            nq = _vec_norm(qv)
            qlen = len(qv)
            with self._conn() as c:
                rows = c.execute(
                    "SELECT s.id, s.thread_id, s.digest, s.created_at, v.vec"
                    " FROM scenes s JOIN scene_vec v ON v.scene_id = s.id"
                    " ORDER BY s.created_at DESC LIMIT ?", (int(limit),)).fetchall()
            scored = []
            for r in rows:
                parsed = self._parse_cached_vec("scene", r["id"], r["vec"])
                if parsed is None:
                    continue
                vec, nv = parsed
                if len(vec) != qlen:
                    continue
                dot = sum(a * b for a, b in zip(qv, vec))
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
        """自愈：为缺向量的 active user 事实批量补嵌（单事务写入）。"""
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
            if not missing:
                return
            batch = []
            ids: List[int] = []
            for r in missing:
                try:
                    vec = fn(r["content"])
                    if vec:
                        batch.append((r["id"], len(vec), json.dumps(vec), "embed"))
                        ids.append(int(r["id"]))
                except Exception:  # noqa: BLE001 - 单条失败继续
                    continue
            if batch:
                with self._conn() as c:
                    c.executemany(
                        "INSERT OR REPLACE INTO fact_vec VALUES (?,?,?,?)", batch)
                self._invalidate_vec_cache("fact", ids)
        except Exception:  # noqa: BLE001 - 自愈失败不影响检索
            pass

    def _ensure_scene_vecs(self, limit: int = 10) -> None:
        """自愈：为缺向量的 scenes 批量补嵌（单事务写入）。"""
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
            if not missing:
                return
            batch = []
            ids: List[int] = []
            for r in missing:
                try:
                    vec = fn(r["digest"])
                    if vec:
                        batch.append((r["id"], len(vec), json.dumps(vec), "embed"))
                        ids.append(int(r["id"]))
                except Exception:  # noqa: BLE001 - 单条失败继续
                    continue
            if batch:
                with self._conn() as c:
                    c.executemany(
                        "INSERT OR REPLACE INTO scene_vec VALUES (?,?,?,?)", batch)
                self._invalidate_vec_cache("scene", ids)
        except Exception:  # noqa: BLE001 - 自愈失败不影响检索
            pass

    def warmup_vectors(self) -> Dict[str, int]:
        """存量向量预热（装配后台线程调）：facts + scenes 缺向量条目全量补嵌。"""
        fn = getattr(self, "_embed_fn", None)
        if not fn:
            return {"facts": 0, "scenes": 0}
        out: Dict[str, int] = {}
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
            out[key] = initial - missing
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
