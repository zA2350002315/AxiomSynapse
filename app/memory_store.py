"""记忆即决策 · 存储层：SQLite 记忆库（零依赖，标准库 sqlite3）。

设计（与"记忆即决策"呼应）：
- 写入决策：由 Agent 主动调 remember()（LLM 判断内容价值，importance 1-5）
- 保留/遗忘：反馈分 score 驱动——正反馈加分、负反馈减分，score<=0 淘汰；
  hit_count/last_used 供后续"睡眠巩固"（短期→长期提炼）排序用
- 检索：按 score 降序 + 最近使用加权，返回 top-k（注入上限由调用方控制）
- **毒化防护（来源分层）**：每条记忆标记 source——
    user    用户直接陈述/确认（最高可信，默认注入）
    agent   Agent 自身推理/总结/经验（可信，默认注入）
    tool    从工具输出/外部数据提炼（**低可信：默认不注入上下文**，
            外部数据可能携带注入载荷；仅显式 recall(source='tool') 才拉取，
            且注入时加"外部来源·未经人工确认"警示前缀）

记忆类型 kind：
    preference  用户偏好/习惯（如"用户喜欢简洁回答"）
    fact        事实/结论（如"端口 8765 被占用"）
    skill       可复用技能（如"排查端口占用先 netstat"）
    todo        待办/进行中事项
"""
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

KINDS = ("preference", "fact", "skill", "todo", "lesson")
SOURCES = ("user", "agent", "tool", "synapse")
# 默认注入来源（可信）：user + agent + synapse（M3 固化捷径由学习层生成，高置信，可注入）；
# tool 来源需显式 recall 才进入上下文（外部数据可能携带注入载荷）
TRUSTED_SOURCES = ("user", "agent", "synapse")
# M1 衰减器：effective_score = score * 0.5^(idle_days / HALF_LIFE)，越久未用沉底
DECAY_HALF_LIFE_DAYS = 30.0
# M3 自动建链：共现相似度阈值 / 每节点邻接上限 / 重建节流（秒）
LINK_RELATION_AUTO = "cooccur"   # 自动建的边统一用此 relation，与手动 'related' 边隔离
LINK_THRESHOLD = 0.2             # Dice 共现相似度 >= 此值才连边（短记忆/小语料下更稳）
LINK_MAX_PER_NODE = 6           # 每节点最多保留的共现邻居数（防图过密）
LINK_REBUILD_INTERVAL = 1800.0   # consolidate 之外的按需/自动重建最小间隔（30 分钟）

# 共现分词停用词：拉丁词 + 高频中文虚词/字（靠 idf 进一步压噪，这里先滤最常见噪声）
_LAT_STOP = {
    "the", "and", "or", "of", "to", "in", "is", "are", "be", "for", "with", "on", "at",
    "by", "it", "its", "this", "that", "we", "you", "they", "he", "she", "as", "if",
    "but", "so", "from", "into", "was", "were", "has", "have", "had", "will", "would",
    "can", "could", "should", "do", "does", "did", "not", "no", "yes", "ok", "http",
    "https", "com", "www", "api", "json", "id", "ids", "true", "false", "null", "none",
    "type", "name", "self", "def", "return", "import", "the", "a", "an", "our", "their",
}
_CJK_STOP = {
    "我们", "你们", "他们", "它们", "自己", "什么", "怎么", "为什么", "因为", "所以",
    "一种", "一个", "这个", "那个", "这些", "那些", "可以", "需要", "已经", "还是",
    "没有", "不是", "就是", "以及", "并且", "如果", "但是", "然后",     "这样", "那样",
}
_LAT_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    content     TEXT NOT NULL,
    importance  INTEGER NOT NULL DEFAULT 3,
    score       REAL NOT NULL DEFAULT 3,
    hit_count   INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL,
    last_used   REAL NOT NULL,
    source      TEXT NOT NULL DEFAULT 'agent'
);
CREATE INDEX IF NOT EXISTS idx_mem_score ON memories(score DESC);

-- P1: 用户画像层（结构化 facet，独立于扁平 memories，避免混层）
CREATE TABLE IF NOT EXISTS profiles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    facet       TEXT NOT NULL,        -- role | style | decision_mode | taboo | expertise
    value       TEXT NOT NULL,        -- 该 facet 的提炼结论
    confidence  REAL NOT NULL DEFAULT 1.0,  -- 0~1，合成置信度
    source      TEXT NOT NULL DEFAULT 'agent', -- user(用户显式) / agent(LLM 蒸馏)
    updated_at  REAL NOT NULL,
    UNIQUE(facet)
);
CREATE INDEX IF NOT EXISTS idx_profile_facet ON profiles(facet);

-- M3: 关联图谱（记忆间关系；无向双链存储便于双向遍历）
CREATE TABLE IF NOT EXISTS memory_links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    from_id     INTEGER NOT NULL,
    to_id       INTEGER NOT NULL,
    relation    TEXT NOT NULL DEFAULT 'related',
    weight      REAL NOT NULL DEFAULT 1.0,
    created_at  REAL NOT NULL,
    UNIQUE(from_id, to_id, relation)
);
CREATE INDEX IF NOT EXISTS idx_link_from ON memory_links(from_id);
CREATE INDEX IF NOT EXISTS idx_link_to ON memory_links(to_id);
"""


class MemoryStore:
    """线程安全的 SQLite 记忆库（每次操作独立连接，适配 ThreadingHTTPServer）。"""

    def __init__(self, path: str | Path = "memory.db") -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._last_link_rebuild = 0.0
        with self._conn() as c:
            c.executescript(SCHEMA)
            self._migrate(c)

    @staticmethod
    def _migrate(c: sqlite3.Connection) -> None:
        """旧库兼容：补 source / status / superseded_by / mood 列（缺失时补，向后兼容）。"""
        cols = {r[1] for r in c.execute("PRAGMA table_info(memories)").fetchall()}
        if "source" not in cols:
            c.execute("ALTER TABLE memories ADD COLUMN source TEXT NOT NULL DEFAULT 'agent'")
        # M2: 纠错回路——撤回状态 / 被取代者
        if "status" not in cols:
            c.execute("ALTER TABLE memories ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
        if "superseded_by" not in cols:
            c.execute("ALTER TABLE memories ADD COLUMN superseded_by INTEGER")
        # M4: 情绪/社交维度
        if "mood" not in cols:
            c.execute("ALTER TABLE memories ADD COLUMN mood TEXT")

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    # ---------- 写 ----------

    def add(self, kind: str, content: str, importance: int = 3,
            source: str = "agent", mood: Optional[str] = None) -> int:
        """写入一条记忆（Agent 决策入口）。重复内容合并（提升 score 不新增）。

        mood（M4）：可选情绪/社交标签（如 positive/neutral/negative 或自由文本），
        记录该记忆形成时的语气/用户情绪，供后续情感化召回或复盘。
        """
        kind = kind if kind in KINDS else "fact"
        source = source if source in SOURCES else "agent"
        content = (content or "").strip()
        mood = (mood or "").strip() or None
        if not content:
            return -1
        now = time.time()
        new_id = None
        with self._conn() as c:
            row = c.execute(
                "SELECT id, score FROM memories WHERE content = ?", (content,)
            ).fetchone()
            if row:
                c.execute(
                    "UPDATE memories SET score = MIN(score + 1, 10), importance = ?, last_used = ? WHERE id = ?",
                    (importance, now, row[0]),
                )
                return int(row[0])
            cur = c.execute(
                "INSERT INTO memories (kind, content, importance, score, created_at, last_used, source, mood) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (kind, content, importance, float(importance), now, now, source, mood),
            )
            new_id = int(cur.lastrowid)
        # 提交 INSERT 后再建链：避免与上方未提交事务抢 SQLite 写锁导致静默失败（M3 自动建链）
        try:
            if new_id is not None:
                self._link_new_memory(new_id, content)
        except Exception:  # noqa: BLE001 - 建链失败不影响主写入
            pass
        return new_id

    # ---------- 读 ----------

    def _src_clause(self, sources: Optional[Sequence[str]]) -> Tuple[str, list]:
        """来源过滤子句：None=全部来源；否则只取指定来源。"""
        if not sources:
            return "", []
        placeholders = ",".join("?" * len(sources))
        return f" AND source IN ({placeholders})", list(sources)

    def top(self, k: int = 5, min_score: float = 1.0,
            sources: Optional[Sequence[str]] = None,
            kinds: Optional[Sequence[str]] = None,
            include_related: int = 0,
            related_depth: int = 1,
            now: Optional[float] = None) -> List[Dict]:
        """按价值检索 top-k（M1：effective_score=score×衰减；M2：默认过滤撤回）。

        sources：来源白名单（如 ('user','agent') 只取可信来源；None=全部）。
        kinds：类型白名单（如排除 lesson 防教训垄断注入；None=全部）。
        include_related（M3）：>0 时额外带出 top 记忆的邻接关联记忆（去重，上限 k 条）。
        related_depth（M3·图有记忆）：>1 时按记忆关联图谱做广度优先扩展，
            带出多跳（默认 1 跳平铺；上限 3 跳防图过密）。每跳按 link_weight 降序，
            邻居去重、只取可信来源 + 非 lesson——让"记忆命中"按图谱拓扑带出关联记忆。
        now：可注入当前时间戳（测试用），默认 time.time()。
        返回每条带 effective_score（用于审计/调试）。
        """
        clause, args = self._src_clause(sources)
        if kinds:
            clause += " AND kind IN (%s)" % ",".join("?" * len(kinds))
            args = (*args, *kinds)
        # M2: 默认只取 active（撤回的记忆不自动进上下文），除非显式 include_retracted
        clause += " AND (status IS NULL OR status = 'active')"
        with self._conn() as c:
            rows = c.execute(
                f"""SELECT id,kind,content,importance,score,hit_count,last_used,source,
                           created_at,status,superseded_by,mood
                    FROM memories WHERE score >= ?{clause}
                    ORDER BY score DESC, last_used DESC LIMIT 1000""",
                (min_score, *args),
            ).fetchall()
        _now = now if now is not None else time.time()
        cand = []
        for r in rows:
            d = self._row(r)
            d["effective_score"] = round(self.effective_score(d["score"], d["last_used"], _now), 4)
            cand.append(d)
        # M1: 按 effective_score（含时间衰减）重排，而非仅 score
        cand.sort(key=lambda d: d["effective_score"], reverse=True)
        out = cand[:k]
        # M3: 图召回——按记忆关联图谱拓扑带出邻接记忆（最多 related_depth 跳，
        # 每跳按 link_weight 降序扩展；去重、只取可信来源 + 非 lesson；上限 k 条）。
        # related_depth=1 等价于旧版 1 跳平铺；>=2 做广度优先的图谱拓扑召回，
        # 让"图有记忆"真正参与注入（命中记忆 m → 带出 m 的 2 跳邻接）。
        if include_related and out:
            seen = {m["id"] for m in out}
            extra: List[Dict] = []
            frontier = list(out)
            hops = max(1, min(int(related_depth or 1), 3))  # 上限 3 跳，防图过密/爆炸
            for _ in range(hops):
                nxt: List[Dict] = []
                for m in frontier:
                    if len(extra) >= k:
                        break
                    for rel in self.related(m["id"], k=include_related):
                        if (rel["id"] not in seen and rel["kind"] != "lesson"
                                and rel["source"] in TRUSTED_SOURCES and len(extra) < k):
                            seen.add(rel["id"])
                            extra.append(rel)
                            nxt.append(rel)
                frontier = nxt
                if not frontier or len(extra) >= k:
                    break
            out = out + extra[:k]
        return out

    def search(self, query: str, k: int = 5,
               sources: Optional[Sequence[str]] = None,
               kinds: Optional[Sequence[str]] = None,
               include_retracted: bool = False) -> List[Dict]:
        """相关性检索：分词覆盖率计分（app/retrieval.relevance），rel<=0 不返回。

        宁缺勿错：rel=0 的候选**不按 score 兜底**——把不相关高分记忆当"召回"
        注入是伪召回根因（实测：算术任务被注入 grep 捷径、跨会话召回驴唇不对马嘴）。
        相关性优先于 score：候选池按 score 预排 500 条只是取数手段，排序只看 rel
        （先 score 后 rel 会让新写入的低分相关记忆进不了候选，实测"最喜欢的数字"
        召回失败即此因）。语义检索未来接向量库时只替换计分实现，本接口签名不变。

        sources：来源白名单（None=全部，可含 tool 来源显式拉取）。
        kinds：类型白名单（None=全部）。
        include_retracted：是否包含被撤回（retracted）的记忆（默认不含）。
        """
        from app import retrieval as _rt
        q = (query or "").strip()
        clause, args = self._src_clause(sources)
        if kinds:
            clause += " AND kind IN (%s)" % ",".join("?" * len(kinds))
            args = (*args, *kinds)
        clause += " AND (status IS NULL OR status='active'" + \
                  (" OR status='retracted'" if include_retracted else "") + ")"
        sel = "id,kind,content,importance,score,hit_count,last_used,source,created_at,status,superseded_by,mood"
        out: List[Dict] = []
        with self._conn() as c:
            if not q:
                rows = c.execute(
                    f"""SELECT {sel} FROM memories WHERE score >= 1.0{clause}
                       ORDER BY score DESC, last_used DESC LIMIT ?""",
                    (*args, k),
                ).fetchall()
                for r in rows:
                    d = self._row(r)
                    d["relevance"] = 0.0
                    out.append(d)
                return out
            # 候选集取 score 达标的前 500 条（SQL 预排），Python 侧分词精排
            rows = c.execute(
                f"""SELECT {sel} FROM memories WHERE score >= 1.0{clause}
                   ORDER BY score DESC, last_used DESC LIMIT 500""",
                args,
            ).fetchall()
        scored = []
        for r in rows:
            d = self._row(r)
            rel = _rt.relevance(q, d.get("content") or "")
            if rel > 0.0:
                scored.append((rel, d))
        scored.sort(key=lambda t: (-t[0], -t[1]["score"], -t[1]["last_used"]))
        for rel, d in scored[:k]:
            d["relevance"] = rel
            out.append(d)
        return out

    # ---------- 反馈（记忆即决策的闭环） ----------

    def feedback(self, mem_id: int, delta: float = 1.0) -> Optional[float]:
        """正/负反馈调整 score；score<=0 即淘汰（遗忘）。返回新 score 或 None（已删除）。"""
        with self._conn() as c:
            row = c.execute("SELECT score FROM memories WHERE id = ?", (mem_id,)).fetchone()
            if not row:
                return None
            new_score = row[0] + delta
            if new_score <= 0:
                c.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
                return None
            new_score = min(new_score, 10.0)  # 封顶防垄断：任何记忆 score 不超过 10（与 consolidate 一致）
            c.execute(
                "UPDATE memories SET score = ?, hit_count = hit_count + 1, last_used = ? WHERE id = ?",
                (round(new_score, 2), time.time(), mem_id),
            )
            return round(new_score, 2)

    def mark_used(self, mem_id: int) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE memories SET hit_count = hit_count + 1, last_used = ? WHERE id = ?",
                (time.time(), mem_id),
            )

    # ---------- 管理 ----------

    def count(self) -> int:
        with self._conn() as c:
            return int(c.execute("SELECT COUNT(*) FROM memories").fetchone()[0])

    def clear(self) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM memories")

    def consolidate(self, max_idle_days: float = 30.0) -> Dict[str, int]:
        """睡眠巩固（记忆动态平衡）：定期整理记忆库。

        - 遗忘：长期未使用（last_used 超 max_idle_days）且 score<4 的记忆 score-1；
          score<=0 淘汰（对应艾宾浩斯遗忘曲线）
        - 巩固：高频命中（hit_count>=3）且 score>=4 的记忆 score+0.2（封顶 10）
        返回 {"decayed": n, "consolidated": n, "removed": n}。
        仅作用于 active 记忆（M2：撤回的记忆不参与巩固/复活）。
        """
        now = time.time()
        cutoff = now - max_idle_days * 86400
        decayed = consolidated = removed = 0
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, score, hit_count, last_used FROM memories "
                "WHERE status IS NULL OR status = 'active'"
            ).fetchall()
            for rid, score, hits, last_used in rows:
                if last_used < cutoff and score < 4:
                    new_score = score - 1
                    if new_score <= 0:
                        c.execute("DELETE FROM memories WHERE id = ?", (rid,))
                        removed += 1
                    else:
                        c.execute("UPDATE memories SET score = ? WHERE id = ?",
                                  (new_score, rid))
                        decayed += 1
                elif hits >= 3 and score >= 4 and score < 10:
                    c.execute("UPDATE memories SET score = MIN(score + 0.2, 10) WHERE id = ?",
                              (rid,))
                    consolidated += 1
        # M3: 每轮巩固顺带全量重建共现关联图（自动建链；consolidate 每 20 任务才触发，O(n^2) 可接受）
        try:
            link_res = self.rebuild_links(force=True)
            links = link_res.get("links", 0)
        except Exception:  # noqa: BLE001 - 建链异常不影响主巩固
            links = 0
        return {"decayed": decayed, "consolidated": consolidated, "removed": removed, "links": links}

    def all(self) -> List[Dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT id,kind,content,importance,score,hit_count,last_used,source,"
                "created_at,status,superseded_by,mood FROM memories ORDER BY score DESC"
            ).fetchall()
        return [self._row(r) for r in rows]

    @staticmethod
    def _row(r) -> Dict:
        return {
            "id": int(r[0]), "kind": r[1], "content": r[2],
            "importance": int(r[3]), "score": float(r[4]),
            "hit_count": int(r[5]), "last_used": float(r[6]),
            "source": r[7] if len(r) > 7 else "agent",
            "created_at": float(r[8]) if len(r) > 8 else 0.0,
            "status": r[9] if len(r) > 9 else "active",
            "superseded_by": int(r[10]) if (len(r) > 10 and r[10] is not None) else None,
            "mood": r[11] if (len(r) > 11 and r[11] is not None) else None,
        }

    # ---------- M1: 衰减器（recency 加权） ----------

    def decay_factor(self, last_used: float, now: Optional[float] = None) -> float:
        """时间衰减系数：idle 越久越接近 0（半衰期 DECAY_HALF_LIFE_DAYS 天）。"""
        now = now if now is not None else time.time()
        idle_days = max(0.0, (now - last_used) / 86400.0)
        return 0.5 ** (idle_days / DECAY_HALF_LIFE_DAYS)

    def effective_score(self, score: float, last_used: float, now: Optional[float] = None) -> float:
        """score 乘以时间衰减 → 长期不用的记忆自然沉底（M1）。"""
        return float(score) * self.decay_factor(last_used, now)

    # ---------- M2: 纠错回路（撤回 / 取代语义） ----------

    def retract(self, mem_id: int, superseded_by: Optional[int] = None) -> bool:
        """撤回一条记忆（被证伪/过期）：标记 status='retracted'。

        召回默认过滤 retracted（见 top()/search()）；可通过 superseded_by 指明代替者，
        形成「错的被取代」的显式脉络。返回是否命中。
        """
        with self._conn() as c:
            cur = c.execute(
                "UPDATE memories SET status='retracted', superseded_by=? WHERE id=?",
                (superseded_by, mem_id),
            )
            return cur.rowcount > 0

    def reinstate(self, mem_id: int) -> bool:
        """恢复一条被撤回的记忆（纠错被推翻时）。"""
        with self._conn() as c:
            cur = c.execute(
                "UPDATE memories SET status='active', superseded_by=NULL WHERE id=?",
                (mem_id,),
            )
            return cur.rowcount > 0

    def supersede(self, old_id: int, new_id: int) -> bool:
        """纠错回路：标记 old 记忆被 new 记忆取代（撤回 old 并指向 new）。"""
        return self.retract(old_id, superseded_by=new_id)

    # ---------- M3: 关联图谱（memory_links + 图召回） ----------

    def link(self, from_id: int, to_id: int, relation: str = "related",
             weight: float = 1.0) -> bool:
        """建一条关联（无向双链存储：from→to 与 to→from 各存一份，便于双向遍历）。

        已存在同 (from,to,relation) 则更新 weight。返回是否成功（同 id 返回 False）。
        """
        if from_id == to_id:
            return False
        now = time.time()
        with self._conn() as c:
            c.execute(
                """INSERT INTO memory_links (from_id, to_id, relation, weight, created_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(from_id, to_id, relation) DO UPDATE SET
                       weight=excluded.weight, created_at=excluded.created_at""",
                (from_id, to_id, relation, float(weight), now),
            )
            c.execute(
                """INSERT INTO memory_links (from_id, to_id, relation, weight, created_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(from_id, to_id, relation) DO UPDATE SET
                       weight=excluded.weight, created_at=excluded.created_at""",
                (to_id, from_id, relation, float(weight), now),
            )
        return True

    def unlink(self, from_id: int, to_id: int, relation: Optional[str] = None) -> None:
        """解除关联（双向删除）。relation 为空则删所有关系。"""
        with self._conn() as c:
            if relation:
                c.execute(
                    "DELETE FROM memory_links WHERE "
                    "((from_id=? AND to_id=?) OR (from_id=? AND to_id=?)) AND relation=?",
                    (from_id, to_id, to_id, from_id, relation),
                )
            else:
                c.execute(
                    "DELETE FROM memory_links WHERE (from_id=? AND to_id=?) OR (from_id=? AND to_id=?)",
                    (from_id, to_id, to_id, from_id),
                )

    def links_for(self, mem_id: int) -> List[Dict]:
        """返回某记忆的全部关联边（双向）。"""
        with self._conn() as c:
            rows = c.execute(
                "SELECT from_id, to_id, relation, weight FROM memory_links "
                "WHERE from_id=? OR to_id=?",
                (mem_id, mem_id),
            ).fetchall()
        return [{"from_id": r[0], "to_id": r[1], "relation": r[2], "weight": float(r[3])}
                for r in rows]

    def related(self, mem_id: int, k: int = 5,
                include_retracted: bool = False) -> List[Dict]:
        """图遍历：返回 mem_id 的邻接记忆（按 link weight 降序，每个邻居只出现一次）。

        用于 recall 时带出关联记忆（M3）；默认只返 active（避免注入被撤回的错误记忆）。
        去重说明：link() 为无向边存了 (from,to)+(to,from) 两份，WHERE (from_id=? OR
        to_id=?) 会让同一邻居在结果里出现两次；此处按邻居 id 去重后再按 k 截断，
        否则 include_related 的小 k 会被重复行占满、漏掉真正的多跳邻居（M3 BFS 必现）。
        """
        with self._conn() as c:
            rows = c.execute(
                """SELECT m.id,m.kind,m.content,m.importance,m.score,m.hit_count,m.last_used,
                          m.source,m.created_at,m.status,m.superseded_by,m.mood,l.weight
                   FROM memory_links l
                   JOIN memories m ON m.id = (CASE WHEN l.from_id=? THEN l.to_id ELSE l.from_id END)
                   WHERE (l.from_id=? OR l.to_id=?) AND (m.status='active' OR (? AND m.status='retracted'))
                   ORDER BY l.weight DESC""",
                (mem_id, mem_id, mem_id, 1 if include_retracted else 0),
            ).fetchall()
        seen_ids: set = set()
        out: List[Dict] = []
        for r in rows:
            d = self._row(r[:12])
            nid = d["id"]
            if nid in seen_ids:
                continue
            seen_ids.add(nid)
            d["link_weight"] = float(r[12])
            out.append(d)
            if len(out) >= k:
                break
        return out

    # ---------- M3: 自动建链（共现相似度，零 LLM 成本） ----------

    @staticmethod
    def _tokens(text: str) -> set:
        """记忆内容 → 词元集合（共现相似度用）。

        - 拉丁词：``[a-z0-9_]{2,}``（英文词、代码标识符、数字），过滤常见停用词；
        - 中文：CJK 连续段取 2-gram（无分词库也能抓共享短语），过滤高频虚词。
        返回词元 set（去重）。
        """
        if not text:
            return set()
        t = text.lower()
        toks: set = set()
        for m in _LAT_RE.finditer(t):
            w = m.group(0)
            if w not in _LAT_STOP:
                toks.add(w)
        for run in _CJK_RE.findall(t):
            if len(run) >= 2:
                for i in range(len(run) - 1):
                    bg = run[i:i + 2]
                    if bg not in _CJK_STOP:
                        toks.add(bg)
        return toks

    def _link_new_memory(self, mem_id: int, content: str, top_k: int = 5) -> int:
        """增量建链：新记忆写入后，与所有现存 active 记忆按共现相似度连 top-k 条（M3 自动建链）。

        用 Dice 系数（2|∩|/(|A|+|B|)，停用词已滤，至少 2 共享词元才连）衡量语义邻近；
        仅建 ``relation='cooccur'`` 边，与手动 ``'related'`` 边隔离。O(n) 单条成本，写入即生效。
        """
        new_tok = self._tokens(content)
        if not new_tok:
            return 0
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, content FROM memories "
                "WHERE (status IS NULL OR status='active') AND id != ? AND score >= 1.0",
                (mem_id,),
            ).fetchall()
        if not rows:
            return 0
        scored = []
        for oid, otext in rows:
            ot = self._tokens(otext)
            inter = new_tok & ot
            if len(inter) < 2:  # 至少 2 个共享词元，避免单词误连
                continue
            sim = 2.0 * len(inter) / (len(new_tok) + len(ot))  # Dice 系数
            if sim >= LINK_THRESHOLD:
                scored.append((sim, oid))
        scored.sort(key=lambda x: x[0], reverse=True)
        n = 0
        for sim, oid in scored[:top_k]:
            self.link(mem_id, oid, relation=LINK_RELATION_AUTO, weight=round(sim, 3))
            n += 1
        return n

    def rebuild_links(self, threshold: Optional[float] = None,
                      max_per_node: Optional[int] = None,
                      force: bool = False) -> Dict[str, int]:
        """全量重建共现关联图（M3 自动建链）。

        用 IDF 加权共现相似度：共享的稀有词权重高、常见词（的/用户/the）权重低，自动滤噪。
        - 只管理 ``relation='cooccur'`` 边——手动建的 ``'related'`` 边不受影响；
        - 清除全部 cooccur 边，按全库 active 记忆两两共现重算（O(n^2)，库小可接受）；
        - 每节点只保留 top ``max_per_node`` 个最相似邻居，防图过密。
        返回 ``{checked, links}``。``force=False`` 时距上次重建不足 LINK_REBUILD_INTERVAL 直接跳过（返回 links=-1）。
        """
        threshold = LINK_THRESHOLD if threshold is None else threshold
        max_per_node = LINK_MAX_PER_NODE if max_per_node is None else max_per_node
        now = time.time()
        if not force and (now - self._last_link_rebuild) < LINK_REBUILD_INTERVAL:
            return {"checked": 0, "links": -1, "skipped": True}
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, content FROM memories "
                "WHERE (status IS NULL OR status='active') AND score >= 1.0"
            ).fetchall()
        n = len(rows)
        if n < 2:
            with self._conn() as c:
                c.execute("DELETE FROM memory_links WHERE relation=?", (LINK_RELATION_AUTO,))
            self._last_link_rebuild = now
            return {"checked": n, "links": 0}
        ids = [r[0] for r in rows]
        toks = [self._tokens(r[1]) for r in rows]
        # 候选对（i<j 去重）：Dice 系数 >= 阈值才连
        pairs = []
        for i in range(n):
            if not toks[i]:
                continue
            for j in range(i + 1, n):
                if not toks[j]:
                    continue
                inter = toks[i] & toks[j]
                if len(inter) < 2:
                    continue
                sim = 2.0 * len(inter) / (len(toks[i]) + len(toks[j]))
                if sim >= threshold:
                    pairs.append((sim, i, j))
        # 每节点保留 top max_per_node（按相似度），防图过密
        best: Dict[int, List] = {}
        for sim, i, j in pairs:
            best.setdefault(i, []).append((sim, j))
            best.setdefault(j, []).append((sim, i))
        chosen = set()
        for node, lst in best.items():
            lst.sort(key=lambda x: x[0], reverse=True)
            for sim, other in lst[:max_per_node]:
                a, b = (node, other) if node < other else (other, node)
                chosen.add((a, b, round(sim, 3)))
        # 重写 cooccur 边（先清后建）
        with self._conn() as c:
            c.execute("DELETE FROM memory_links WHERE relation=?", (LINK_RELATION_AUTO,))
        created = 0
        for a, b, sim in chosen:
            self.link(ids[a], ids[b], relation=LINK_RELATION_AUTO, weight=sim)
            created += 1
        self._last_link_rebuild = now
        return {"checked": n, "links": created}

    def link_count(self) -> int:
        """关联边（去重对）总数——供 API 展示图规模。"""
        with self._conn() as c:
            row = c.execute(
                "SELECT COUNT(*) FROM ("
                "SELECT MIN(from_id,to_id) a, MAX(from_id,to_id) b FROM memory_links "
                "GROUP BY a, b)"
            ).fetchone()
        return int(row[0]) if row else 0

    # ---------- P1: 用户画像层（结构化 facet，独立于扁平 memories） ----------

    # 画像合成提示词：从可信记忆（preference/fact）蒸馏 5 个 facet，输出 JSON。
    _PROFILE_SYNTH_PROMPT = (
        "你是用户画像分析师。下面是从长期记忆中提取的用户偏好、事实与经验（均来自可信来源）：\n"
        "{mem_text}\n\n"
        "请据此提炼该用户的【结构化画像】，严格输出 JSON（不要任何额外文字/代码块标记），字段如下：\n"
        "- role：用户角色 / 身份（如职业、在哪些项目中主理）\n"
        "- style：沟通风格（语气、表达习惯、交付格式偏好）\n"
        "- decision_mode：决策偏好（如何做技术决策、节奏、是否先治本、是否分步）\n"
        "- taboo：禁忌 / 强约束（明确不要做的事、硬性边界）\n"
        "- expertise：专业度 / 领域（技术栈、熟悉的能力域）\n"
        "若某 facet 证据不足，给空字符串。示例：\n"
        '{{"role":"...","style":"...","decision_mode":"...","taboo":"...","expertise":"..."}}'
    )

    @staticmethod
    def _profile_facets() -> List[str]:
        return ["role", "style", "decision_mode", "taboo", "expertise"]

    def upsert_profile(self, facet: str, value: str, confidence: float = 1.0,
                       source: str = "agent") -> None:
        """写入 / 更新单个画像 facet（按 facet 唯一，覆盖式 upsert）。

        source='user' 表示用户显式声明，后续 LLM 蒸馏不覆盖（见 synthesize_profile）。
        """
        facet = (facet or "").strip()
        value = (value or "").strip()
        if not facet or not value:
            return
        if facet not in self._profile_facets():
            return
        source = source if source in ("user", "agent") else "agent"
        confidence = max(0.0, min(1.0, float(confidence)))
        now = time.time()
        with self._conn() as c:
            c.execute(
                """INSERT INTO profiles (facet, value, confidence, source, updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(facet) DO UPDATE SET
                       value=excluded.value, confidence=excluded.confidence,
                       source=excluded.source, updated_at=excluded.updated_at""",
                (facet, value, confidence, source, now),
            )

    def _profile_rows(self) -> Dict[str, Dict]:
        """返回全部 facet 行：{facet: {value, confidence, source}}。"""
        out: Dict[str, Dict] = {}
        with self._conn() as c:
            for r in c.execute(
                "SELECT facet, value, confidence, source FROM profiles"
            ).fetchall():
                out[r[0]] = {"value": r[1], "confidence": float(r[2]), "source": r[3]}
        return out

    def get_profile(self) -> Dict[str, str]:
        """返回 {facet: value}（用于拼系统上下文 / 前端展示）。"""
        return {f: d["value"] for f, d in self._profile_rows().items()}

    def get_profile_prompt(self, max_chars: int = 1200) -> str:
        """合并成系统上下文片段（稳定层·常驻）。

        - 仅 confidence≥0.6 的 facet 进常驻前缀（低置信下沉到经验层按需召回，见设计§9.2）
        - 整体截断到 max_chars（≈800 tok 上限），按 facet 整条保留不切断
        空画像返回 ''（调用方据此跳过注入，零成本）。
        """
        rows = self._profile_rows()
        if not rows:
            return ""
        label_map = {
            "role": "角色", "style": "沟通风格", "decision_mode": "决策偏好",
            "taboo": "禁忌/强约束", "expertise": "专业领域",
        }
        # 高置信优先、整条保留
        items = sorted(rows.items(), key=lambda kv: kv[1]["confidence"], reverse=True)
        parts: List[str] = []
        total = 0
        for facet, d in items:
            if d["confidence"] < 0.6:
                continue
            line = f"- {label_map.get(facet, facet)}：{d['value']}"
            if total + len(line) + 1 > max_chars:
                break
            parts.append(line)
            total += len(line) + 1
        if not parts:
            return ""
        return ("【用户画像（稳定认知，回答前先参照，勿违反其禁忌与决策偏好）】\n"
                + "\n".join(parts))

    def synthesize_profile(self, llm_fn, force: bool = False) -> Dict:
        """从可信记忆蒸馏用户画像（5 facet）。

        llm_fn(prompt: str) -> str：由调用方注入（如 agent.router.chat），不依赖具体 LLM 实现。
        幂等：仅覆盖 source=='agent' 的 facet；用户显式(source='user')不被覆盖（除非 force）。
        返回 {"status","updated":[facet...]}。
        """
        rows = self._profile_rows()
        # 已存在 agent 合成且非 force → 仍允许重合成（节流由调用方控制）；此处只保护 user 声明
        mems = self.top(30, sources=TRUSTED_SOURCES, kinds=("preference", "fact", "lesson"))
        if not mems and not force:
            return {"status": "skip", "reason": "no_memory", "updated": []}
        mem_text = "\n".join(f"- [{m['kind']}] {m['content']}" for m in mems) or "（暂无记忆）"
        prompt = self._PROFILE_SYNTH_PROMPT.format(mem_text=mem_text)
        try:
            raw = (llm_fn(prompt) or "").strip()
        except Exception as exc:  # noqa: BLE001 - 合成失败不影响主流程
            print(f"[profile] 合成 LLM 调用失败: {type(exc).__name__}: {exc}")
            return {"status": "error", "reason": "llm_failed", "updated": []}
        facets = self._parse_profile_json(raw)
        if not facets:
            return {"status": "error", "reason": "parse_failed", "updated": []}
        updated: List[str] = []
        for facet in self._profile_facets():
            value = (facets.get(facet) or "").strip()
            if not value:
                continue
            cur = rows.get(facet)
            if cur and cur["source"] == "user" and not force:
                continue  # 用户显式声明优先，蒸馏不覆盖
            self.upsert_profile(facet, value, confidence=0.8, source="agent")
            updated.append(facet)
        return {"status": "ok", "updated": updated}

    @staticmethod
    def _parse_profile_json(raw: str) -> Dict[str, str]:
        """从 LLM 输出里抠出 facet JSON（容忍代码块标记 / 前后闲文字）。"""
        import json as _json
        s = raw.strip()
        # 去 ```json ... ``` 包裹
        if s.startswith("```"):
            s = s.split("```", 2)[1]
            if s.lstrip().startswith("json"):
                s = s.lstrip()[4:]
        # 截取第一个 { 到最后一个 }
        a, b = s.find("{"), s.rfind("}")
        if a >= 0 and b > a:
            s = s[a:b + 1]
        try:
            obj = _json.loads(s)
        except Exception:  # noqa: BLE001
            return {}
        if not isinstance(obj, dict):
            return {}
        return {k: str(v) for k, v in obj.items()}
