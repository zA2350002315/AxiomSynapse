"""自我改进规则库（Self-improvement Rules）—— 人脑模拟「经验固化 + 动态平衡」。

失败教训 → 强制规则：credit 归因出的教训反复出现（score≥4）→ 自动升级为规则
注入系统提示强制遵守。规则不是「只增不减的堆」，而是「有进有出的活系统」：

- 同源限制：同一 error_type 只保留最新 1 条（防同类刷屏）
- 失效淘汰：规则注入后仍犯同类错误 → 规则无效 → 删除
- 时间衰减：久未验证有效（超期）→ 自动删除（遗忘）
- 有效性续命：任务未犯该类错误 → 规则续命（证明在起作用）

对应人脑：基底节程序化 + 小脑学习 + 遗忘曲线（动态平衡，不是无限堆积）。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

RULES_PATH = Path(__file__).resolve().parents[1] / "rules.json"
MAX_RULES = 20          # 规则总数上限
MAX_AGE_DAYS = 14       # 未验证有效的最长存活天数（超期遗忘）

# 注入压缩（防 system prompt 膨胀、弱模型忽视）：只注入最重要的至多 N 条、
# 总字数不超过上限，每条压成单行硬约束。与「机制层优先、提示词只留通用原则」哲学对齐。
MAX_INJECT_RULES = 5     # 单轮注入 system prompt 的规则硬上限
INJECT_CHAR_CAP = 480    # 注入文本总字数硬上限（中文约 240 字）

_LOCK = threading.Lock()
_RULES: Dict[str, dict] = {}   # error_type -> {text, created, last_hit, hits}
_LOADED = False


def _load() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    try:
        if RULES_PATH.exists():
            data = json.loads(RULES_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if isinstance(v, dict) and v.get("text"):
                        _RULES[str(k)] = {
                            "text": str(v["text"]),
                            "created": float(v.get("created", 0)),
                            "last_hit": float(v.get("last_hit", 0)),
                            "hits": int(v.get("hits", 0)),
                        }
            elif isinstance(data, list):  # 兼容旧版纯文本列表
                for i, x in enumerate(data):
                    t = str(x).strip()
                    if t:
                        _RULES[f"legacy-{i}"] = {"text": t, "created": time.time(),
                                                 "last_hit": time.time(), "hits": 0}
    except Exception:  # noqa: BLE001 - 损坏容忍
        pass


def _persist() -> None:
    try:
        RULES_PATH.write_text(
            json.dumps(_RULES, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def add(text: str, error_type: str = "generic") -> bool:
    """加入/替换一条规则（同 error_type 只保留最新一条）。返回是否新增。"""
    t = (text or "").strip().strip('"')
    if not t or len(t) > 200:
        return False
    et = (error_type or "generic").strip()[:40]
    _load()
    now = time.time()
    with _LOCK:
        is_new = et not in _RULES
        if is_new and len(_RULES) >= MAX_RULES:
            return False
        _RULES[et] = {"text": t, "created": now, "last_hit": now, "hits": 0}
        _persist()
    return is_new


def note_failure(error_type: str) -> bool:
    """规则注入后仍犯同类错误 → 规则无效 → 删除。返回是否删除了规则。"""
    et = (error_type or "").strip()[:40]
    _load()
    with _LOCK:
        if et in _RULES:
            del _RULES[et]
            _persist()
            return True
    return False


def note_success() -> None:
    """任务成功/未犯任何已归因错误 → 所有活跃规则续命（证明在起作用）。"""
    _load()
    now = time.time()
    with _LOCK:
        changed = False
        for r in _RULES.values():
            r["last_hit"] = now
            r["hits"] = r.get("hits", 0) + 1
            changed = True
        if changed:
            _persist()


def sweep(max_age_days: int = MAX_AGE_DAYS) -> int:
    """时间衰减：超过 N 天未验证有效的规则删除（遗忘）。返回删除数。"""
    _load()
    cutoff = time.time() - max_age_days * 86400
    with _LOCK:
        dead = [et for et, r in _RULES.items() if r.get("last_hit", 0) < cutoff]
        for et in dead:
            del _RULES[et]
        if dead:
            _persist()
    return len(dead)


def text() -> str:
    """注入文本（空规则零开销）。

    硬压缩：只注入最重要的至多 ``MAX_INJECT_RULES`` 条、总字数不超过
    ``INJECT_CHAR_CAP``，每条压成单行硬约束。避免 system prompt 膨胀导致弱模型
    忽视，也契合「机制层优先、提示词只留通用原则」的设计哲学。
    """
    _load()
    if not _RULES:
        return ""
    # 按命中次数 + 最近生效排序，优先保留「还在起作用」的规则
    ranked = sorted(_RULES.values(),
                    key=lambda x: (x.get("hits", 0), x.get("last_hit", 0)),
                    reverse=True)
    lines: List[str] = []
    total = 0
    for r in ranked:
        t = (r.get("text") or "").strip().rstrip("。").strip()
        if not t:
            continue
        line = f"- {t}"
        if lines and total + len(line) > INJECT_CHAR_CAP:
            break
        lines.append(line)
        total += len(line)
        if len(lines) >= MAX_INJECT_RULES:
            break
    if not lines:
        return ""
    body = "\n".join(lines)
    return ("\n\n## 硬约束（引擎从历史失败固化的强制规则，必须遵守，简短优先）：\n"
            + body)


def all_rules() -> List[dict]:
    _load()
    return [{"error_type": et, **r} for et, r in sorted(_RULES.items())]


def remove(error_type: str) -> bool:
    """删除单条规则（前端手动管理：用户认为规则过时/错误时）。"""
    _load()
    with _LOCK:
        if error_type in _RULES:
            del _RULES[error_type]
            _persist()
            return True
    return False


def clear() -> None:
    _load()
    with _LOCK:
        _RULES.clear()
        _persist()
