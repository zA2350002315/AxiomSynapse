"""app/storage.py — 存储抽象层（2026-09-11）。"""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Dict, List, Optional, Protocol, Sequence, Tuple, runtime_checkable

logger = logging.getLogger("synapse.storage")

from app.app_paths import WRITABLE_DIR as PROJECT_ROOT

_DBS: Dict[str, Tuple[str, str, str]] = {
    "tasks":                 ("task_db", "SA_TASK_DB", "./data/task.db"),
    "artifacts":             ("artifacts_db", "SA_ARTIFACTS_DB", "./data/artifacts.db"),
    "automation":            ("automation_db", "SA_AUTOMATION_DB", "./data/automation.db"),
    "checkpoint":            ("checkpoint_db", "SA_CHECKPOINT_DB", "./data/checkpoint.db"),
    "ledger":                ("ledger_db", "SA_LEDGER_DB", "./data/ledger.db"),
    "auth":                  ("auth_db", "SA_AUTH_DB", "./data/auth.db"),
    "transcripts":           ("transcripts_db", "SA_TRANSCRIPTS_DB", "./data/transcripts.db"),
    "memory":                ("memory_db", "SA_MEMORY_PATH", "./data/memory.db"),
    "feedback":              ("feedback_db", "SA_FEEDBACK_DB", "./data/feedback.jsonl"),
    "durable_tasks":         ("durable_tasks_db", "SA_DURABLE_TASKS_DB", "./data/durable_tasks.db"),
    "session_checkpoints":    ("session_checkpoints_db", "SA_SESSION_CHECKPOINTS_DB",
                              "./data/session_checkpoints.db"),
    "orchestration_history": ("orchestration_history_db", "SA_ORCHESTRATION_HISTORY_DB",
                              "./data/orchestration_history.db"),
}

_LEGACY: Dict[str, str] = {
    "tasks.db": "tasks",
    "synapse_artifacts.db": "artifacts",
    "automations.db": "automation",
    "synapse_checkpoints.db": "checkpoint",
    "app/synapse_checkpoints.db": "checkpoint",  # 旧默认路径曾落在 app/ 下
    "synapse_ledger.db": "ledger",
    "transcripts.db": "transcripts",
    "memory.db": "memory",
    "feedback.jsonl": "feedback",
}

@runtime_checkable
class Store(Protocol):
    """持久化存储组件的最小契约。"""

    @property
    def db_path(self) -> str:
        ...

    def connect(self) -> sqlite3.Connection:
        ...

def resolve(rel_default: str | Path, env_var: Optional[str] = None) -> Path:
    """解析单个存储路径：环境变量优先，相对路径锚定项目根，确保父目录存在。"""
    override = os.environ.get(env_var) if env_var else None
    p = Path(override) if override else Path(rel_default)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    p.parent.mkdir(parents=True, exist_ok=True)
    return p

def db_path(name: str) -> Path:
    """按注册表解析存储库路径（env > config.storage.<attr> > 默认）。"""
    attr, env_var, default = _DBS[name]
    from app.config import get_config
    cfg = getattr(get_config().storage, attr, None) or default
    return resolve(cfg, env_var)

def connect(path: str | Path, row_factory=None) -> sqlite3.Connection:
    """统一 SQLite 连接：短连接纪律（每操作独立连接，避免跨线程共享句柄）。"""
    p = Path(path)
    if p.parent and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=10)
    if row_factory is not None:
        c.row_factory = row_factory
    return c

def ensure_schema(conn: sqlite3.Connection, schema_id: str, migrations: Sequence[str]) -> int:
    """按序应用未执行的迁移脚本，返回本次应用条数。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_version("
        "  schema_id TEXT PRIMARY KEY,"
        "  version INTEGER NOT NULL,"
        "  updated_at REAL NOT NULL)")
    row = conn.execute(
        "SELECT version FROM schema_version WHERE schema_id = ?", (schema_id,)).fetchone()
    current = row[0] if row else 0
    applied = 0
    for i in range(current, len(migrations)):
        conn.executescript(migrations[i])
        conn.execute(
            "INSERT INTO schema_version(schema_id, version, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(schema_id) DO UPDATE SET version=excluded.version, updated_at=excluded.updated_at",
            (schema_id, i + 1, time.time()))
        conn.commit()
        applied += 1
    return applied

def migrate_legacy_dbs() -> List[Tuple[str, str]]:
    """把项目根遗留的 *.db / feedback.jsonl / artifacts/ 搬入 data/。"""
    moved: List[Tuple[str, str]] = []
    for legacy_name, key in _LEGACY.items():
        env_var = _DBS[key][1]
        if os.environ.get(env_var):
            continue
        src = PROJECT_ROOT / legacy_name
        if not src.exists():
            continue
        dst = db_path(key)
        if dst.exists():
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.suffix == ".db":
                from contextlib import closing
                import tempfile
                fd, temp_name = tempfile.mkstemp(dir=dst.parent, suffix=".migrating")
                os.close(fd)
                temporary = Path(temp_name)
                try:
                    with closing(sqlite3.connect(src)) as source, closing(sqlite3.connect(temporary)) as target:
                        source.backup(target)
                    os.link(temporary, dst)
                finally:
                    temporary.unlink(missing_ok=True)
            else:
                shutil.move(str(src), str(dst))
            moved.append((str(src), str(dst)))
        except (OSError, sqlite3.Error) as e:
            logger.warning("migrate legacy %s -> %s failed: %s", src, dst, e)

    art_src = PROJECT_ROOT / "artifacts"
    if art_src.is_dir():
        art_dst = db_path("artifacts").parent / "artifacts"
        if not art_dst.exists():
            try:
                art_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(art_src), str(art_dst))
                moved.append((str(art_src), str(art_dst)))
            except OSError as e:
                logger.warning("migrate artifacts dir failed: %s", e)

    if moved:
        logger.info("[storage] 遗留存储搬迁至 data/：%s", moved)
    return moved

try:
    migrate_legacy_dbs()
except Exception as _e:  # noqa: BLE001 - 搬迁失败不阻塞启动（退回旧路径行为）
    logger.warning("[storage] 遗留搬迁跳过: %s", _e)
