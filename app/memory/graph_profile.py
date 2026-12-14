"""记忆双链图、睡眠巩固、文档摘要与用户画像操作（供 MemoryStore 组合使用）。"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .schema import (
    _CAPACITY,
    _PROFILE_FACETS,
    _RETRACT_TTL_DAYS,
    _now,
)


class _MemoryGraphProfileMixin:
    def get_doc(self, key: str = "brief") -> Optional[str]:
        """读取持久化记忆文档（MEMORY.md 层）。"""
        with self._conn() as c:
            row = c.execute("SELECT content FROM memdoc WHERE key=?",
                            (key,)).fetchone()
        return row[0] if row else None

    def set_doc(self, content: str, key: str = "brief") -> None:
        """写入/更新记忆文档（面板编辑或 LLM 蒸馏产物）。"""
        with self._conn() as c:
            c.execute(
                "INSERT INTO memdoc(key, content, updated_at) VALUES (?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET content=excluded.content,"
                " updated_at=excluded.updated_at",
                (key, content.strip(), _now()))

    def doc_updated_at(self, key: str = "brief") -> Optional[float]:
        with self._conn() as c:
            row = c.execute("SELECT updated_at FROM memdoc WHERE key=?",
                            (key,)).fetchone()
        return row[0] if row else None


    # ---------- 关联图（手动 related + 相似度自动重建） ----------

    def link(self, from_id: int, to_id: int,
             relation: str = "related", weight: float = 1.0) -> bool:
        if from_id == to_id:
            return False
        with self._conn() as c:
            dup = c.execute(
                "SELECT 1 FROM links WHERE from_id=? AND to_id=? AND relation=?",
                (from_id, to_id, relation)).fetchone()
            if dup:
                return True
            c.execute(
                "INSERT INTO links(from_id, to_id, relation, weight, created_at)"
                " VALUES (?,?,?,?,?)", (from_id, to_id, relation, float(weight), _now()))
            return True

    def links_for(self, mem_id: int) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, from_id, to_id, relation, weight, created_at FROM links"
                " WHERE from_id=? OR to_id=? ORDER BY created_at DESC",
                (mem_id, mem_id)).fetchall()
        keys = ("id", "from_id", "to_id", "relation", "weight", "created_at")
        return [dict(zip(keys, r)) for r in rows]

    def related(self, mem_id: int, k: int = 10,
                include_retracted: bool = True) -> List[Dict[str, Any]]:
        sql = ("SELECT f.* FROM links l JOIN facts f ON"
               " (f.id = CASE WHEN l.from_id=? THEN l.to_id ELSE l.from_id END)"
               " WHERE (l.from_id=? OR l.to_id=?)"
               + ("" if include_retracted else " AND f.status='active'")
               + " LIMIT ?")
        with self._conn() as c:
            rows = c.execute(sql, (mem_id, mem_id, mem_id, int(k))).fetchall()
        return [dict(r) for r in rows]

    def rebuild_links(self, threshold: Optional[float] = None,
                      max_per_node: Optional[int] = None,
                      force: bool = False) -> Dict[str, Any]:
        """相似度自动建链（relation='similar'）：活跃事实 token 重叠 ≥ 阈值。"""
        threshold = 0.38 if threshold is None else float(threshold)
        max_per_node = 5 if max_per_node is None else int(max_per_node)
        from app.memory.retrieval import relevance
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, content FROM facts WHERE status='active'"
                " ORDER BY last_used DESC LIMIT 300").fetchall()
        added = checked = 0
        for i, (a_id, a_txt) in enumerate(rows):
            if added >= 200:
                break
            per = 0
            for b_id, b_txt in rows[i + 1:]:
                checked += 1
                if per >= max_per_node:
                    break
                if relevance(a_txt, b_txt) >= threshold:
                    if self.link(a_id, b_id, relation="similar", weight=0.5):
                        added += 1
                        per += 1
        return {"checked": checked, "links": added}

    def consolidate(self, max_idle_days: float = 30.0) -> Dict[str, int]:
        """睡眠巩固（每 20 任务触发）：TTL 清理 + 容量 LRU + 相似链重建 + 候选淘汰。"""
        now = _now()
        stats = {"purged": 0, "lru": 0}
        stats["purged_candidates"] = self.sweep_candidates()
        with self._conn() as c:
            # TTL：撤回后长期未复活的事实
            _ttl_ids = [r[0] for r in c.execute(
                "SELECT id FROM facts WHERE status='retracted' AND last_used < ?",
                (now - _RETRACT_TTL_DAYS * 86400,)).fetchall()]
            stats["purged"] += self._delete_fact_rows(c, _ttl_ids)
            # 低分推断事实（agent/tool 来源且久未命中）
            _low_ids = [r[0] for r in c.execute(
                "SELECT id FROM facts WHERE source IN ('agent','tool') AND score < 2"
                " AND last_used < ?",
                (now - max(max_idle_days, 30.0) * 86400,)).fetchall()]
            stats["purged"] += self._delete_fact_rows(c, _low_ids)
            n = int(c.execute(
                "SELECT COUNT(*) FROM facts WHERE status='active'").fetchone()[0])
            if n > _CAPACITY:
                rows = c.execute(
                    "SELECT id, score, last_used FROM facts"
                    " WHERE status='active'").fetchall()
                ranked = sorted(rows, key=lambda r: self._decay(r[1], r[2]))
                drop = [r[0] for r in ranked[: n - _CAPACITY]]
                self._delete_fact_rows(c, drop)
                stats["lru"] = len(drop)
            # 孤儿向量自愈：修复前"删主表不同步从表"留下的存量孤儿行（幂等、低成本）
            c.execute("DELETE FROM fact_vec WHERE fact_id NOT IN (SELECT id FROM facts)")
            c.execute(
                "DELETE FROM scene_vec WHERE scene_id NOT IN (SELECT id FROM scenes)")
            c.execute("DELETE FROM facts_fts WHERE rowid NOT IN (SELECT id FROM facts)")
        self.rebuild_links()
        return stats

    # ---------- 画像层（纯函数派生缓存） ----------

    def _profile_rows(self) -> Dict[str, Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT facet, value, confidence, source FROM profile").fetchall()
        return {r[0]: {"value": r[1], "confidence": r[2], "source": r[3]}
                for r in rows}

    def upsert_profile(self, facet: str, value: str,
                       confidence: float = 1.0, source: str = "user") -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO profile(facet, value, confidence, source, updated_at)"
                " VALUES (?,?,?,?,?) ON CONFLICT(facet) DO UPDATE SET"
                " value=excluded.value, confidence=excluded.confidence,"
                " source=excluded.source, updated_at=excluded.updated_at",
                (facet, value.strip(), float(confidence), source, _now()))

    def rebuild_profile(self) -> Dict[str, int]:
        """画像层重建 = 清缓存（原子事实不受影响，下次 synthesize 重新派生）。"""
        with self._conn() as c:
            n = int(c.execute("SELECT COUNT(*) FROM profile").fetchone()[0])
            c.execute("DELETE FROM profile")
        return {"cleared": n}

    def synthesize_profile(self, llm_fn, force: bool = False) -> Dict[str, Any]:
        """从 user 明示事实派生画像（LLM 合成；source=user 的手动项不被覆盖）。"""
        corpus = [m for m in self.top(40, sources=("user",))
                  if m["kind"] in ("preference", "fact")]
        if not corpus:
            return {"ok": False, "error": "无 user 明示记忆可派生"}
        locked = {f for f, d in self._profile_rows().items()
                  if d.get("source") == "user" and not force}
        prompt = (
            "根据以下用户明示的事实/偏好，推断用户画像。只输出一个 JSON 对象，"
            '键限于 {"role","style","decision_mode","taboo","expertise"}，'
            "没有依据的键省略。不要输出任何其他文字。\n\n"
            + "\n".join(f"- {m['content']}" for m in corpus))
        raw = (llm_fn(prompt) or "").strip()
        try:
            data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
        except Exception:
            return {"ok": False, "error": "LLM 输出无法解析为 JSON", "raw": raw[:200]}
        written = 0
        for facet, value in data.items():
            if facet in _PROFILE_FACETS and facet not in locked and str(value).strip():
                self.upsert_profile(facet, str(value).strip(),
                                    confidence=0.8, source="agent")
                written += 1
        return {"ok": True, "written": written, "locked": sorted(locked)}
