"""超级进化记忆 · 第 1 层：原文存档层（transcripts，FTS5 全文检索）。"""
import hashlib
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from synapse_agent.storage import BaseTranscriptStore  # 依赖倒置：本类实现引擎所需抽象接口

MAX_CONTENT_CHARS = 6000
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
    """线程安全的原文存档库（每次操作独立连接，适配 ThreadingHTTPServer）。"""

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

    def log_messages(self, thread_id: str, messages: Sequence[Dict]) -> int:
        """把一轮对话消息落盘（自动去重），返回**本次实际新增**条数。"""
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

    def search_transcripts(self, query: str, k: int = 5,
                           roles: Optional[Sequence[str]] = None) -> List[Dict]:
        """FTS5 全文检索原文（trigram 中文按字符匹配）。"""
        q = (query or "").strip()
        if not q:
            return []
        k = max(1, min(int(k), 30))
        role_clause, role_args = self._role_clause(roles)

        with self._conn() as c:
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
            old_ids = [r[0] for r in c.execute(
                "SELECT id FROM transcripts WHERE ts < ?", (cutoff,)).fetchall()]
            if old_ids:
                c.executemany("DELETE FROM transcripts_fts WHERE rowid=?", [(i,) for i in old_ids])
                c.executemany("DELETE FROM transcripts WHERE id=?", [(i,) for i in old_ids])
                deleted += len(old_ids)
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
