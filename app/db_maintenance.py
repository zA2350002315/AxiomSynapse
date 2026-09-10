"""数据库维护：TTL 清理 + VACUUM，启动时调用一次。"""
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import logging

logger = logging.getLogger("synapse.db-maintenance")

_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def prune_checkpoints(db_path: str | None = None, max_age_days: float = 30.0, keep_recent: int = 20) -> int:
    """清理旧会话检查点：超过 max_age_days 的删除；超 keep_recent 个时删最旧的。"""
    path = db_path or str(_PROJECT_ROOT / "app" / "synapse_checkpoints.db")
    if not Path(path).exists():
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
    deleted = 0
    try:
        with sqlite3.connect(path) as c:
            # 按时间删
            cur = c.execute("DELETE FROM checkpoints WHERE updated_at < ?", (cutoff,))
            deleted += cur.rowcount
            # 超数量时删最旧的
            cnt = c.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0]
            if cnt > keep_recent:
                cur = c.execute(
                    "DELETE FROM checkpoints WHERE thread_id IN ("
                    "SELECT thread_id FROM checkpoints ORDER BY updated_at ASC LIMIT ?)",
                    (cnt - keep_recent,))
                deleted += cur.rowcount
        if deleted:
            with sqlite3.connect(path) as c:
                c.execute("VACUUM")
    except Exception as e:
        logger.warning("checkpoint prune failed: %s", e)
    return deleted


def run_all_maintenance() -> dict:
    """启动时执行所有数据库维护。返回各库清理条数。"""
    results = {}
    try:
        from app.transcript_store import TranscriptStore
        ts = TranscriptStore(str(_PROJECT_ROOT / "transcripts.db"))
        results["transcripts"] = ts.prune(max_age_days=30, max_rows=500)
    except Exception as e:
        logger.warning("transcript maintenance failed: %s", e)
        results["transcripts"] = -1

    try:
        from app.ledger import GraphLedger
        ledger = GraphLedger()
        results["ledger"] = ledger.prune(max_age_days=30)
    except Exception as e:
        logger.warning("ledger maintenance failed: %s", e)
        results["ledger"] = -1

    try:
        results["checkpoints"] = prune_checkpoints(max_age_days=30, keep_recent=20)
    except Exception as e:
        logger.warning("checkpoint maintenance failed: %s", e)
        results["checkpoints"] = -1

    logger.info("db maintenance done: %s", results)
    return results
