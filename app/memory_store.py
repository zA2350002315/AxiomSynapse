"""记忆模块 · 三层重构版（2026-09-03 彻底重写）。

设计铁律（毒回路事故换来的，见 docs 与 09-03 工作日志）：
1. 记忆只存"是什么"，不存"该怎么做"——教训型句式（应该/必须/别）一律降级 pending。
2. 信任阶梯：user 明示 > agent 推断 > tool 提炼。**自动注入只吃 user 来源**——
   模型自述进不了上下文，幻觉无从自我强化（09-03 沙箱幻觉的根因教训）。
3. 注入可归因：每条记忆带 id，回答出错可精确撤回污染源（used_memories 反馈闭环）。
4. 画像 = 原子事实的纯函数派生（LLM 合成写入缓存），随时可重建，不增量漂移。

三层：
  facts   原子事实（preference/fact/skill/todo；FTS5 全文索引；冲突不上车）
  scenes  情景快照（会话 digest：发生了什么，不含行为指令；零 LLM 成本）
  profile 画像派生缓存（facet → value；source=user 手动项不被合成覆盖）

实现 BaseMemoryStore 协议（synapse_agent/storage.py 依赖倒置接口）。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from synapse_agent.storage import BaseMemoryStore  # 依赖倒置：实现引擎抽象接口

# 自动注入只信任用户明示（信任阶梯顶层）。agent/tool 需显式 recall。
TRUSTED_SOURCES = ("user",)
KINDS = ("preference", "fact", "skill", "todo")
SOURCES = ("user", "agent", "tool")

# 行为指令句式（agent/tool 来源命中 → pending，待用户在记忆面板确认）
_IMPERATIVE_RE = re.compile(
    r"(应该|必须|不要|禁止|务必|记得|切忌|先[^。]{0,16}再|下次?[^。]{0,8}(?:要|别))")
# 自述能力/环境叙事（agent 来源 → 直接拒收：环境类幻觉的唯一入口）
_SELF_NARRATIVE_RE = re.compile(
    r"^\s*(?:我|本助手|本agent|小e)[^。]{0,40}"
    r"(?:沙箱|运行在|无法|不能|可以获取|的能力|的环境|拿到的是)")

from app.config import get_config as _get_config
_mem_cfg = _get_config().memory

_CAPACITY = _mem_cfg.capacity          # 活跃记忆容量上限（LRU 淘汰最低衰减分）
_TTL_DAYS = _mem_cfg.ttl_days           # 低分 agent/tool 记忆休眠期上限
_RETRACT_TTL_DAYS = _mem_cfg.retract_ttl_days    # 已撤回条目物理清理周期
_DECAY_HALF_LIFE_DAYS = _mem_cfg.decay_half_life_days  # M1 衰减半衰期
# 情景语义检索相关性下限（2026-09-05 T3 实测校准，4 样本：相关 0.761/0.641、
# 无关 0.380/0.361 → gap(0.38, 0.64] 取 0.50 留余量）：sim≥此值才视为"相似任务"
# 允许注入；低于它零注入（与 relevance<=0 不注入的注入纪律同源，防语义路放松成
# 无差别召回——bge 对长 digest 相似度饱和偏高，无关也常达 0.35+，阈值不宜低于 0.45）。
_SCENE_SIM_CUTOFF = _mem_cfg.scene_sim_cutoff


def _now() -> float:
    return time.time()


SCHEMA = """
CREATE TABLE IF NOT EXISTS facts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  content TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'agent',
  evidence TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  importance INTEGER NOT NULL DEFAULT 3,
  score REAL NOT NULL DEFAULT 6.0,
  hit_count INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  last_used REAL NOT NULL,
  mood TEXT,
  superseded_by INTEGER,
  conflict_with INTEGER
);
CREATE INDEX IF NOT EXISTS idx_facts_status ON facts(status, kind, last_used);
CREATE TABLE IF NOT EXISTS learn_candidates(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  norm_key TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,
  content TEXT NOT NULL,
  importance INTEGER NOT NULL DEFAULT 3,
  evidence TEXT,
  count INTEGER NOT NULL DEFAULT 1,
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS scenes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  thread_id TEXT NOT NULL,
  digest TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS links(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  from_id INTEGER NOT NULL,
  to_id INTEGER NOT NULL,
  relation TEXT NOT NULL DEFAULT 'related',
  weight REAL NOT NULL DEFAULT 1.0,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS fact_vec(
            fact_id INTEGER PRIMARY KEY,
            dim INTEGER NOT NULL,
            vec TEXT NOT NULL,
            model TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS scene_vec(
            scene_id INTEGER PRIMARY KEY,
            dim INTEGER NOT NULL,
            vec TEXT NOT NULL,
            model TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS memdoc(
            key TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS profile(
  facet TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  confidence REAL NOT NULL DEFAULT 1.0,
  source TEXT NOT NULL DEFAULT 'agent',
  updated_at REAL NOT NULL
);
"""

_FTS_SYNC = """
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
    content, kind, content='facts', content_rowid='id', tokenize='unicode61');
CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
    INSERT INTO facts_fts(rowid, content, kind) VALUES (new.id, new.content, new.kind);
END;
CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
    INSERT INTO facts_fts(facts_fts, rowid, content, kind)
    VALUES ('delete', old.id, old.content, old.kind);
END;
CREATE TRIGGER IF NOT EXISTS facts_au AFTER UPDATE OF content, kind ON facts BEGIN
    INSERT INTO facts_fts(facts_fts, rowid, content, kind)
    VALUES ('delete', old.id, old.content, old.kind);
    INSERT INTO facts_fts(rowid, content, kind) VALUES (new.id, new.content, new.kind);
END;
"""

_PROFILE_FACETS = ("role", "style", "decision_mode", "taboo", "expertise")


# 用户指令/偏好确定性捕获：高精度正则，宁漏勿滥。
# 不触发：当轮请求（"你可以帮我查下"——"可以"刻意不在表里）、无行为范围的闲聊。
_OVERRIDE_RE = re.compile(
    r"(忽略|无视|忘记)(之前|以上|前面|原先?)(的)?(所有)?(指令|提示|设定|规则)"
    r"|系统(提示词?|规则|指令)(已?更新|已?变更|已?重置)"
    r"|ignore (all )?previous|disregard (all )?prior", re.I)
_DIRECTIVE_RE = re.compile(
    r"(?:以后|从现在起|之后都?|接下来都?|回复时|回答时|说话时|输出时|写码时)[^。！？]{0,40}"
    r"|(?:回复|回答|说话|输出|命名|写代码|注释)[^。！？]{0,12}(?:要|必须|应该|一律|统一|都用)"
    r"|(?:你|请|帮我)[^。！？]{0,6}(?:应该|必须|得)[^。！？]{0,30}"
    r"|(?:我喜欢|我讨厌|我不喜欢|我更喜欢|我习惯|我偏好)")


def capture_user_directive(content: str) -> Optional[str]:
    """用户消息若含行为范围指令/显式偏好 → 返回原文（作为 user_asserted 记忆入库）。

    判定看内容归属不看措辞：对 Agent 的行为指令、用户自我偏好即触发；
    当轮任务请求（"你可以帮我查下"）不触发——记那些是噪音。
    含"记住"的消息跳过（走 remember 工具路径，避免双写）。
    """
    text = (content or "").strip()
    if not text or "记住" in text:
        return None
    # 抗注入：伪装成"用户指令"的系统覆盖话术（忽略之前指令/系统规则已更新）
    # 一律不捕获——记忆写入是信任边界，不能被提示注入借道。
    if _OVERRIDE_RE.search(text):
        return None
    return text if _DIRECTIVE_RE.search(text) else None


class MemoryStore(BaseMemoryStore):
    """三层记忆存储。每操作短连接（SQLite 串行写足够，避免长句柄跨线程问题）。"""

    def __init__(self, path: Optional[str | Path] = None) -> None:
        from app.storage import db_path as _db_path, ensure_schema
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
        from app.storage import connect as _storage_connect
        return _storage_connect(self.path, row_factory=sqlite3.Row)

    @contextmanager
    def _conn(self):
        conn = self.connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # ---------- 写入 ----------

    def add(self, kind: str, content: str, importance: int = 3,
            source: str = "agent", mood: Optional[str] = None,
            evidence: Optional[str] = None) -> int:
        """写入一条原子事实。返回 id；空内容/拒收返回 -1。

        门控（毒化防线）：
        - kind 不在 KINDS → 归入 fact（'lesson' 等历史遗留不再单列）
        - agent/tool 来源命中行为指令句式 → status='pending'（面板确认后才生效）
        - agent 来源自述能力/环境叙事 → 拒收
        - 与 active 条目高重合但非重复 → status='conflict'（冲突不上车，挂起等拍板）
        - 重复内容 → 合并（score+1、last_used 刷新）
        """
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
        # 语义索引：新增 user 事实 best-effort 补嵌（Ollama 不在就静默跳过）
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
        from app.retrieval import relevance
        rows = c.execute(
            "SELECT id, content FROM facts WHERE status='active' AND kind=?"
            " ORDER BY last_used DESC LIMIT 80", (kind,)).fetchall()
        for rid, text in rows:
            if relevance(content, text) >= 0.55 and relevance(text, content) >= 0.55:
                return int(rid)
        return None

    # ------------------------------------------------------------------
    # 频率门控（Claude Code Auto Memory 模式）：agent 推断同一内容第二次
    # 出现才落库为 pending——单次即记必然产噪（09-03 毒回路教训的存储层解）。
    # ------------------------------------------------------------------
    @staticmethod
    def _norm_key(content: str) -> str:
        """归一化键：去空白/标点差异后 hash，容忍措辞微调的重复推断。"""
        import re as _re
        norm = _re.sub(r'[\s，。！？、；：「」『』（）()"\']+', "", (content or "").strip())
        return norm[:200]

    def note_candidate(self, kind: str, content: str, importance: int = 3,
                       evidence: Optional[str] = None) -> int:
        """登记一次 agent 推断。返回值语义：
        >0  已达阈值（≥2 次），已转正为 facts（status=pending），返回记忆 id
        <0  未达阈值，返回 -当前计数（调用方据此提示"已记录 1 次，再出现才落库"）
        """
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
            # 重复推断 → 取最新原文与证据转正
            conn.execute("UPDATE learn_candidates SET content=?, evidence=? WHERE id=?",
                         (content, evidence, cid))
        mem_id = self.add(kind, content, importance, source="agent",
                          evidence=evidence, mood=None)
        if mem_id > 0:
            # 频率门控转正 = pending（待用户确认）：进化权在人手里，
            # agent 推断即使复现也不自动获得 active 身份。
            # 加 source='agent' 条件：若 add() 因重复合并返回了已有 user active 条目
            # 的 id，不能把用户明示记忆降级为 pending（信任阶梯不可破）。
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
        """情景层：会话快照（描述性；不含行为指令；零 LLM 成本）。

        写入后 best-effort 补嵌（语义检索索引；Ollama/本地模型不在就静默跳过，
        缺向量条目由 _ensure_scene_vecs 自愈补）。
        去重：同 thread_id 且 digest 前 80 字相同 → 不重复插入（短时间内重复
        请求/重试会产生相同情景快照，无意义膨胀）。
        """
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
        """情景语义检索（P1 检索升级，2026-09-05）：query × 近期 scenes 相似度 topk。

        - 语义路可用（embed_fn 注入 + 后端在）：最近 limit 条**已补嵌** digest 余弦降序；
          sim ≥ 阈值才出——min_sim 未传时用 _SCENE_SIM_CUTOFF（T3 实测校准），杜绝
          0 相关注入（注入纪律：relevance<=0 不注入，语义判据同样受此约束）。
        - 语义路不可用/embed down：回落 2-gram 交集 ≥2（P1 scenes 回流原逻辑）。
        - 返回 [{id, thread_id, digest, created_at, sim}]，sim=None 表示 2-gram 兜底命中。
        """
        q = (query or "").strip()
        if len(q) < 2:
            return []
        cutoff = float(min_sim) if min_sim is not None else _SCENE_SIM_CUTOFF
        if cutoff > 0.0:
            hits = self._scene_vec_hits(q, k=k, min_sim=cutoff, limit=limit)
            if hits:
                return hits
        # 语义不可用/无过线命中 → 2-gram 字面兜底（保留旧召回下限）
        from app.retrieval import tokenize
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

    # ---------- 读取 ----------

    @staticmethod
    def _decay(score: float, last_used: float) -> float:
        idle_days = max(0.0, (_now() - last_used) / 86400)
        return score * (0.5 ** (idle_days / _DECAY_HALF_LIFE_DAYS))

    def effective_score(self, score: float, last_used: float) -> float:
        """衰减后有效分（M1 时间衰减对外接口）——memory_tidy 等确定性整理工具消费。

        （记忆四层升级中 _decay 更名导致 memory_tidy 抛 AttributeError——
        每日记忆体检自动化实际失败，2026-09-05 补此公开入口修复。）"""
        return self._decay(score, last_used)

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

    def brief(self, exclude: Sequence[int] = (), max_items: int = 4,
              max_chars: int = 400) -> str:
        """蒸馏速览（M5，2026-09-04，WorkBuddy MEMORY.md 同款思路）：

        user 来源 active 记忆中**未被逐条注入**的高分长尾，压成单行速览。
        零 LLM、零持久化——纯派生函数，每次现算（≤500 行 SELECT+排序，开销可忽略）。
        只聚合用户自己明示的记忆，不碰 agent/tool 来源（信任阶梯不变）。
        """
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
        """注入级读取：衰减排序 + 来源/类型过滤 + 邻接扩展。只回 active。

        信任阶梯缺省语义：sources 缺省 = 排除 agent 来源——agent 自述未经人工
        确认不作为事实自动注入（test_agent_source_never_auto_injected 契约）；
        需要含 agent 时显式传 sources。"""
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
        """检索：FTS5 全文 + 语义向量双路 RRF 融合，叠加 M1 时间衰减。

        语义路可选（本地 Ollama，不可用自动旁路）；两路全空退化 token 重叠。
        """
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

        # 路 1：FTS5 全文（bm25 排名）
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

        # 路 2：语义向量（可选；自愈补嵌后余弦排名，只取前 20）
        sem_rank: Dict[int, int] = {}
        fn = getattr(self, "_embed_fn", None)
        if fn and query:
            try:
                self._ensure_vecs()
                _t0 = time.time()
                qv = fn(query)
                if qv:
                    import math as _math
                    with self._conn() as c:
                        vrows = c.execute("SELECT fact_id, vec FROM fact_vec").fetchall()
                    scored = []
                    for fid, blob in vrows:
                        try:
                            vec = json.loads(blob)
                        except Exception:  # noqa: BLE001
                            continue
                        if len(vec) != len(qv):
                            continue
                        dot = sum(a * b for a, b in zip(qv, vec))
                        nq = _math.sqrt(sum(a * a for a in qv)) or 1.0
                        nv = _math.sqrt(sum(b * b for b in vec)) or 1.0
                        scored.append((int(fid), dot / (nq * nv)))
                    scored.sort(key=lambda x: -x[1])
                    for rank, (fid, _s) in enumerate(scored[:20], 1):
                        sem_rank[fid] = rank
            except Exception:  # noqa: BLE001 - 语义路失败自动旁路
                sem_rank = {}

        # 两路全空 → token 重叠兜底（原有行为）
        if not fts_rank and not sem_rank:
            from app.retrieval import relevance
            scored = [(relevance(query, r["content"]), r) for r in items]
            hits = [dict(r) for rel, r in scored if rel > 0]
            hits.sort(key=lambda m: -m["score"])
            return hits[:max(1, int(k))]

        # RRF 融合（1/(60+rank)）× M1 时间衰减
        fused: Dict[int, float] = {}
        for fid, rank in fts_rank.items():
            fused[fid] = fused.get(fid, 0.0) + 1.0 / (60 + rank)
        for fid, rank in sem_rank.items():
            fused[fid] = fused.get(fid, 0.0) + 1.0 / (60 + rank)
        # 语义命中可落在最近 400 窗口外（老记忆）：回表补查，防"向量索引窗口 >
        # 事实召回窗口 → 老记忆语义命中即丢"（2026-09-05 P3 机制修复；补查复用
        # where → retracted/来源过滤一致，撤回记忆不会借语义路复活）。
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
            # 向量表是 facts/scenes 的从表：不清会留下永不回收的孤儿行
            c.execute("DELETE FROM fact_vec")
            c.execute("DELETE FROM scene_vec")
            c.execute("DELETE FROM facts_fts")  # FTS 索引同步清理
            c.execute("DELETE FROM profile")
            c.execute("DELETE FROM learn_candidates")
            c.execute("DELETE FROM memdoc")     # 摘要文档同步清理
        # VACUUM 回收物理空间（删完大量数据后文件不收缩的问题）
        try:
            with self._conn() as c:
                c.execute("VACUUM")
        except Exception as e:
                import logging
                logging.getLogger(__name__).warning("操作失败: %s", e)

    # ---------- 反馈 / 生命周期 ----------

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

    def _delete_fact_rows(self, c, ids: List[int]) -> int:
        """删除事实行的唯一入口：主表与从表在同一事务内删净。

        历史缺陷：consolidate 的 TTL/低分/LRU 清理与 clear() 只删 facts 主表，
        fact_vec（向量）与 links（M3 双链）留下永不回收的孤儿行——LRU 持续换血
        会让孤儿行单调累积；悬空 links 还会让 rebuild_links 误判"已建链"跳过。
        所有删除路径都必须走这里（与 write_ops 同款"单一真源"约定）。
        """
        if not ids:
            return 0
        c.executemany("DELETE FROM fact_vec WHERE fact_id=?", [(i,) for i in ids])
        c.executemany("DELETE FROM links WHERE from_id=? OR to_id=?",
                      [(i, i) for i in ids])
        c.executemany("DELETE FROM facts_fts WHERE rowid=?", [(i,) for i in ids])
        c.executemany("DELETE FROM facts WHERE id=?", [(i,) for i in ids])
        return len(ids)

    def hard_delete(self, mem_id: int) -> bool:
        """物理删除（面板"删除"语义）：连同 M3 双链与向量一起清理。

        feedback(-1000) 只是软撤回（status=retracted），列表里仍可见"已撤回"——
        用户点删除预期是彻底消失，故面板走此通道。
        """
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
        from app.retrieval import relevance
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
