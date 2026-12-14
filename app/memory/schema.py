"""记忆模块 · 三层重构版（2026-09-03 彻底重写）。"""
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

TRUSTED_SOURCES = ("user",)
KINDS = ("preference", "fact", "skill", "todo")
SOURCES = ("user", "agent", "tool")

_IMPERATIVE_RE = re.compile(
    r"(应该|必须|不要|禁止|务必|记得|切忌|先[^。]{0,16}再|下次?[^。]{0,8}(?:要|别))")
_SELF_NARRATIVE_RE = re.compile(
    r"^\s*(?:我|本助手|本agent|小e)[^。]{0,40}"
    r"(?:沙箱|运行在|无法|不能|可以获取|的能力|的环境|拿到的是)")

from app.config import get_config as _get_config
_mem_cfg = _get_config().memory

_CAPACITY = _mem_cfg.capacity          # 活跃记忆容量上限（LRU 淘汰最低衰减分）
_TTL_DAYS = _mem_cfg.ttl_days           # 低分 agent/tool 记忆休眠期上限
_RETRACT_TTL_DAYS = _mem_cfg.retract_ttl_days    # 已撤回条目物理清理周期
_DECAY_HALF_LIFE_DAYS = _mem_cfg.decay_half_life_days  # M1 衰减半衰期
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
    """用户消息若含行为范围指令/显式偏好 → 返回原文（作为 user_asserted 记忆入库）。"""
    text = (content or "").strip()
    if not text or "记住" in text:
        return None
    if _OVERRIDE_RE.search(text):
        return None
    return text if _DIRECTIVE_RE.search(text) else None

