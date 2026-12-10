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

