"""超级进化记忆 · 第 1 层：原文存档层（transcripts，FTS5 全文检索）。

设计定位（见 docs/SUPER_MEMORY_REQ.md）：
- 引擎每次 run 结束后，把本会话（thread_id）的 user/assistant/tool 消息**自动落盘**到 SQLite。
- **零 LLM 成本**：全文检索全部用 SQLite 原生 FTS5（trigram tokenizer，中文按字符匹配，
  无需分词库）；本机 SQLite ≥ 3.34（实测 3.53.1）支持 trigram。
- **去重（FR-1.3）**：同一条消息（thread_id + role + content 哈希）不重复写入。
  用 ``sha1(thread_id|role|content)`` 作 UNIQUE 列，``INSERT OR IGNORE`` 落盘——
  否则每轮 run 会带着**相同历史消息**重跑，导致 transcripts 表每轮膨胀。
- **独立于 memory.db**（非功能需求）：单独 transcripts.db，可单独清理，不污染经验记忆库。
- **安全（FR-4 非功能）**：tool 输出也落盘，但检索结果**不自动注入上下文**
  （只在 ContextCompressor 裁剪时兜底拉 1-2 条 user/assistant 原文）；沿用来源分层毒化防护。

性能：落盘为 INSERT OR IGNORE（每轮 ≤ 数十条）；FTS5 查询毫秒级。
"""
import hashlib
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from synapse_agent.storage import BaseTranscriptStore  # 依赖倒置：本类实现引擎所需抽象接口

# 单条 content 存储上限（字符）：避免巨型 tool 输出撑爆 DB / FTS 索引。
# 完整输出仍保留在 session 消息与 checkpoint 中；存档仅用于检索召回。
MAX_CONTENT_CHARS = 6000
# 可被存档的角色（与安全/毒化防护一致：system 等注入提示不入存档，避免每轮刷库）
ARCHIVE_ROLES = ("user", "assistant", "tool")

SCHEMA = """
CREATE TABLE IF NOT EXISTS transcripts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   TEXT NOT NULL,
    role        TEXT NOT NULL,          -- user / assistant / tool
    content     TEXT NOT NULL,
    msg_hash    TEXT NOT NULL UNIQUE,   -- sha1(thread_id|role|content) 去重键
    ts          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tr_thread ON transcripts(thread_id, ts);
CREATE INDEX IF NOT EXISTS idx_tr_role ON transcripts(role);

-- FTS5 全文索引（trigram：中文无需分词，按 3 字符子串匹配）
CREATE VIRTUAL TABLE IF NOT EXISTS transcripts_fts USING fts5(
    content, thread_id, role,
    tokenize='trigram'
);
"""


def _msg_hash(thread_id: str, role: str, content: str) -> str:
    """sha1(thread_id|role|content) —— 跨 run 去重键。"""
    return hashlib.sha1(f"{thread_id}|{role}|{content}".encode("utf-8")).hexdigest()


class TranscriptStore(BaseTranscriptStore):
    """线程安全的原文存档库（每次操作独立连接，适配 ThreadingHTTPServer）。

    结构实现 :class:`synapse_agent.storage.BaseTranscriptStore` Protocol。
    """

    def __init__(self, path: Optional[str | Path] = None) -> None:
        from app.infra.storage import db_path as _db_path, ensure_schema
        self.path = str(path) if path else str(_db_path("transcripts"))
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            ensure_schema(c, "transcripts", [SCHEMA, "DELETE FROM transcripts_fts; INSERT INTO transcripts_fts(rowid, content, thread_id, role) SELECT id, content, thread_id, role FROM transcripts;"])

    @property
    def db_path(self) -> str:
        return self.path

    def connect(self) -> sqlite3.Connection:
        from app.infra.storage import connect as _storage_connect
        return _storage_connect(self.path)

    @contextmanager
    def _conn(self):
        conn = self.connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # ---------- 写：自动落盘 + 去重 ----------

    def log_messages(self, thread_id: str, messages: Sequence[Dict]) -> int:
        """把一轮对话消息落盘（自动去重），返回**本次实际新增**条数。

        - 仅存档 ``user/assistant/tool`` 角色（system 等注入提示不入存档）。
        - 去重键 ``sha1(thread_id|role|content)``，``INSERT OR IGNORE``：
          同一消息（含跨 run 的相同历史消息）不重复写。
        - FTS5 索引仅在**真正插入**时同步（用 changes() 判定 OR IGNORE 是否生效），
          保证 base 表与 FTS 索引一致、不出现孤儿 FTS 行。

        返回新增条数（去重命中记为 0），便于调用方审计。
        """
        thread_id = str(thread_id or "")
        if not thread_id or not messages:
            return 0
        inserted = 0
        now = time.time()
        with self._conn() as c:
            for m in messages:
                if not isinstance(m, dict):
                    continue
                role = (m.get("role") or "").strip()
                if role not in ARCHIVE_ROLES:
                    continue
                content = m.get("content")
                if isinstance(content, (list, tuple)):  # 多模态 content 退化成文本
                    content = " ".join(
                        p.get("text", "") if isinstance(p, dict) else str(p) for p in content
                    )
                if not isinstance(content, str):
                    content = "" if content is None else str(content)
                content = content.strip()
                if not content:
                    continue
                if len(content) > MAX_CONTENT_CHARS:
                    content = content[:MAX_CONTENT_CHARS]
                h = _msg_hash(thread_id, role, content)
                # 去重落盘：OR IGNORE 命中 UNIQUE 则 changes()=0
                c.execute(
                    "INSERT OR IGNORE INTO transcripts (thread_id, role, content, msg_hash, ts) "
                    "VALUES (?,?,?,?,?)",
                    (thread_id, role, content, h, now),
                )
                if c.execute("SELECT changes()").fetchone()[0] > 0:
                    c.execute(
                        "INSERT INTO transcripts_fts (rowid, content, thread_id, role) VALUES (last_insert_rowid(),?,?,?)",
                        (content, thread_id, role),
                    )
                    inserted += 1
        return inserted

    # ---------- 读：全文检索 ----------

    def search_transcripts(self, query: str, k: int = 5,
                           roles: Optional[Sequence[str]] = None) -> List[Dict]:
        """FTS5 全文检索原文（trigram 中文按字符匹配）。

        - ``query`` 过短（<3 字符）trigram 无法索引 → 回退 base 表 ``LIKE`` 扫描。
        - FTS5 ``MATCH`` 异常（特殊字符等）→ 同样回退 ``LIKE``，保证检索不崩。
        - ``roles``：来源白名单（如 ('user','assistant') 裁剪兜底时只取可信原文）；
          None=全部角色（含 tool 输出，仅用于 /api/search 展示，不注入上下文）。
        - 返回 [{thread_id, role, content, ts, snippet}]（snippet 为命中高亮片段）。
        """
        q = (query or "").strip()
        if not q:
            return []
        k = max(1, min(int(k), 30))
        role_clause, role_args = self._role_clause(roles)

        with self._conn() as c:
            # 长查询走 FTS5 trigram；短查询/异常回退 LIKE
            if len(q) >= 3:
                try:
                    safe = q.replace('"', '""')
                    rows = c.execute(
                        f"""SELECT transcripts_fts.thread_id, transcripts_fts.role, transcripts_fts.content, transcripts.ts,
                                   snippet(transcripts_fts, 0, '【', '】', '…', 12) AS snip
                            FROM transcripts_fts JOIN transcripts ON transcripts.id=transcripts_fts.rowid
                            WHERE transcripts_fts MATCH ?{role_clause.replace("role", "transcripts_fts.role")}
                            ORDER BY ts DESC LIMIT ?""",
                        (f'"{safe}"', *role_args, k),
                    ).fetchall()
                    if rows:
                        return [self._hit(r) for r in rows]
                except sqlite3.Error:
                    pass  # 回退 LIKE
            # LIKE 兜底（短查询或 FTS 异常）：base 表扫描
            like = f"%{q}%"
            rows = c.execute(
                f"""SELECT thread_id, role, content, ts,
                           substr(content, max(1, instr(content, ?) - 12), 60) AS snip
                    FROM transcripts
                    WHERE content LIKE ?{role_clause}
                    ORDER BY ts DESC LIMIT ?""",
                (q, like, *role_args, k),
            ).fetchall()
        return [self._hit(r) for r in rows]

    @staticmethod
    def _role_clause(roles: Optional[Sequence[str]]) -> tuple:
        if not roles:
            return "", []
        allowed = [r for r in roles if r in ARCHIVE_ROLES]
        if not allowed:
            return "", []
        placeholders = ",".join("?" * len(allowed))
        return f" AND role IN ({placeholders})", list(allowed)

    @staticmethod
    def _hit(r) -> Dict:
        ts = float(r[3]) if r[3] else 0.0
        return {
            "thread_id": r[0],
            "role": r[1],
            "content": r[2],
            "ts": ts,
            "time": time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "",
            "snippet": r[4] or "",
        }

    # ---------- 管理 ----------

    def count(self) -> int:
        with self._conn() as c:
            return int(c.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0])

    def clear(self) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM transcripts")
            c.execute("DELETE FROM transcripts_fts")

    def prune(self, max_age_days: float = 30.0, max_rows: int = 500) -> int:
        """TTL 清理：删超过 max_age_days 的旧存档；超 max_rows 时删最旧的。返回删除条数。"""
        now = time.time()
        cutoff = now - max_age_days * 86400
        deleted = 0
        with self._conn() as c:
            # 按时间删
            old_ids = [r[0] for r in c.execute(
                "SELECT id FROM transcripts WHERE ts < ?", (cutoff,)).fetchall()]
            if old_ids:
                c.executemany("DELETE FROM transcripts_fts WHERE rowid=?", [(i,) for i in old_ids])
                c.executemany("DELETE FROM transcripts WHERE id=?", [(i,) for i in old_ids])
                deleted += len(old_ids)
            # 超行数上限时删最旧的
            cnt = c.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0]
            if cnt > max_rows:
                drop_ids = [r[0] for r in c.execute(
                    "SELECT id FROM transcripts ORDER BY ts ASC LIMIT ?", (cnt - max_rows,)).fetchall()]
                c.executemany("DELETE FROM transcripts_fts WHERE rowid=?", [(i,) for i in drop_ids])
                c.executemany("DELETE FROM transcripts WHERE id=?", [(i,) for i in drop_ids])
                deleted += len(drop_ids)
        if deleted:
            try:
                with self._conn() as c:
                    c.execute("VACUUM")
            except Exception as e:
                    import logging
                    logging.getLogger(__name__).warning("操作失败: %s", e)
        return deleted
