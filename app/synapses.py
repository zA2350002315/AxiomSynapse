"""突触权重（Synapse Weights）—— 图路由学习的记忆层。

「状态-突触图」的突触落地：记录图中每条**边**（from_node → to_node）的
历史执行统计（次数 / 成功 / 失败 / 平均耗时），Router 决策时据此注入
"路径健康度"，让图随使用自适应——跑得多的路越走越顺，常失败的路被绕开。

数据来源：GraphTracer 事件流（node_end → 下一 node_start 推导边），
在 ToolAgent 每轮结束后 ingest。内存 dict + JSON 落盘（防重启丢）。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# SA_SYNAPSE_DB 可覆盖学习态落盘位置（隔离实例/灰度 A/B 用，避免污染生产 synapses.json）
_DB_ENV = os.environ.get("SA_SYNAPSE_DB")
DB_PATH = Path(_DB_ENV).resolve() if _DB_ENV else Path(__file__).resolve().parents[1] / "synapses.json"
# 可重入锁：ingest_events 持锁期间会调用 record()（内部再次加锁），
# threading.Lock 会死锁，必须 RLock。
_LOCK = threading.RLock()

# edge_key: "from>to" -> {count, ok, fail, dur_sum}
_WEIGHTS: Dict[str, Dict[str, float]] = {}
_LOADED = False
_SEEN: set = set()  # 已记账的边事件指纹（幂等：防跨轮重复喂）

# ---- M1 决策信用（边挑路）----
_DECISIONS: Dict[str, Dict[str, Dict[str, Any]]] = {}   # dp -> choice -> {count,ok,fail,last_ts}
_LAST_SWITCH: Dict[str, float] = {}                     # dp -> 上次切换时间戳（冷却用）
# ---- M2 路径压缩（路缩短）----
_PATH_STATS: Dict[str, Dict[str, Any]] = {}             # fingerprint -> 路径统计

# 决策点默认选项（best_choice 据此判定"是否切换"，避免频繁横跳）
# D1 默认 end：无信用数据时先收尾、不反思（直接省掉 Reflexion 轮，token -30%+）；
# 仅当历史数据强证明"reflect 更优"才切到 reflect（滞回+冷却保护，见 best_choice）。
_DECISION_DEFAULTS = {"D1": "end", "D2": "revise", "D3": "give_up"}
_COOLDOWN = 600.0  # 同一决策点 10 分钟内至多切换 1 次

ACTION_PREFIX = "action:"   # action 级伪边前缀：action:<tool> → llm_node


def _load() -> None:
    global _LOADED, _WEIGHTS, _DECISIONS, _LAST_SWITCH, _PATH_STATS
    if _LOADED:
        return
    _LOADED = True
    try:
        if DB_PATH.exists():
            data = json.loads(DB_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                # 边权重：顶层且 key 含 ">"（兼容旧格式，避免误吞 decisions 等子树）
                for k, v in data.items():
                    if ">" in k and isinstance(v, dict):
                        _WEIGHTS[k] = v
                _DECISIONS.update(data.get("decisions", {}) or {})
                _LAST_SWITCH.update(data.get("last_switch", {}) or {})
                _PATH_STATS.update(data.get("path_stats", {}) or {})
    except Exception:  # noqa: BLE001 - 损坏文件容忍
        pass


def _persist() -> None:
    try:
        data = dict(_WEIGHTS)  # 边权重保持顶层（兼容旧格式 reader）
        data["decisions"] = _DECISIONS
        data["last_switch"] = _LAST_SWITCH
        data["path_stats"] = _PATH_STATS
        tmp = DB_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(DB_PATH)
    except OSError:
        pass


def record(from_node: str, to_node: str, ok: bool = True, duration_ms: float = 0.0,
            neutral: bool = False) -> None:
    """记一条边执行：from_node → to_node。ok=该路径是否走通。

    neutral=True 时只累加 count 不更新 ok/fail（用于 action 级"选择"边：
    LLM 选定某 action 但成败未知，仅记频次，供因果化统计候选分布）。
    """
    if not from_node or not to_node:
        return
    _load()
    key = f"{from_node}>{to_node}"
    with _LOCK:
        w = _WEIGHTS.setdefault(key, {"count": 0, "ok": 0, "fail": 0, "dur_sum": 0.0})
        w["count"] += 1
        if not neutral:
            w["ok"] += 1 if ok else 0
            w["fail"] += 0 if ok else 1
            w["dur_sum"] += float(duration_ms or 0)
            if ok:
                w["last_ok_ts"] = time.time()  # 最近成功走通时间（衰减窗口用）
        cnt = w["count"]
    # 每 20 条落盘一次（高频不刷盘）
    if cnt % 20 == 0:
        _persist()


def ingest_events(events: List[dict]) -> int:
    """从 tracer 事件流推导边并记账（node_end → 下一个 node_start，按 ts 排序、按 thread+run 分组）。

    返回本次新增边数。供 ToolAgent 每轮结束后调用。
    """
    _load()
    n = 0
    try:
        cur = sorted(events, key=lambda e: (e.get("ts") or "", e.get("event") == "run_start"))
    except TypeError:
        return 0
    # 按 (thread_id, run 序号) 分组推导边
    runs: Dict[Tuple[str, int], List[dict]] = {}
    rc = 0
    last_run_start = -1
    for e in cur:
        tid = e.get("thread_id", "")
        if e.get("event") == "run_start":
            rc += 1
            last_run_start = rc
        runs.setdefault((tid, last_run_start), []).append(e)
    # 去重指纹集上限（长跑防无界增长）：超限整体清空——_SEEN 只防跨轮重复喂入，
    # 清空后最坏情况是少量边被重复记账（统计弱化但不致方向错误），可接受
    if len(_SEEN) > 100_000:
        _SEEN.clear()
    for (tid, run), seq in runs.items():
        for i in range(len(seq) - 1):
            a, b = seq[i], seq[i + 1]
            if a.get("event") == "node_end" and b.get("event") == "node_start":
                from_n = a.get("node")
                to_n = b.get("node")
                if from_n and to_n:
                    fp = (tid, run, a.get("ts"), f"{from_n}>{to_n}")
                    # 整段判重+记账持锁（RLock：内部 record() 重入安全）——
                    # 并发 ingest 时防 _SEEN 竞态导致重复记账
                    with _LOCK:
                        if fp in _SEEN:
                            continue
                        _SEEN.add(fp)
                        record(from_n, to_n, ok=(a.get("status") != "error"),
                               duration_ms=a.get("duration_ms") or 0)
                        n += 1
    return n


def stats(limit: int = 12) -> List[dict]:
    """全部边统计（按失败率降序/次数降序），供前端/报告。"""
    _load()
    with _LOCK:
        items = []
        for key, w in _WEIGHTS.items():
            f, t = key.split(">", 1)
            cnt = int(w.get("count", 0))
            ok = int(w.get("ok", 0))
            items.append({
                "from": f, "to": t, "count": cnt, "ok": ok,
                "fail": int(w.get("fail", 0)),
                "ok_rate": round(ok / cnt * 100, 1) if cnt else 100.0,
                "avg_dur_ms": round(w.get("dur_sum", 0) / cnt, 1) if cnt else 0.0,
            })
    items.sort(key=lambda x: (-x["fail"], -x["count"]))
    return items[:limit]


def edge_health(from_node: str, to_node: str) -> str:
    """单边健康度摘要（注入 Router 决策的提示文本）；无边数据返回空。"""
    _load()
    with _LOCK:
        w = _WEIGHTS.get(f"{from_node}>{to_node}")
    if not w or not w.get("count"):
        return ""
    cnt = int(w["count"])
    ok = int(w["ok"])
    rate = round(ok / cnt * 100, 0)
    fail = cnt - ok
    note = ""
    if rate >= 80:
        note = "（高成功率路径）"
    elif rate >= 50:
        note = "（成功率中等）"
    else:
        note = "（⚠ 失败率偏高，谨慎走此路径）"
    return f"[突触] 路径 {from_node}→{to_node}：{cnt} 次执行，成功率 {rate:.0f}%{note}"


def health_summary() -> str:
    """全部边的健康度汇总（注入 planner/route 决策，限 6 条关键边）。"""
    items = stats(limit=6)
    if not items:
        return ""
    lines = ["[突触权重·路径健康度]"]
    for it in items:
        mark = "✅" if it["ok_rate"] >= 80 else ("⚠️" if it["ok_rate"] < 60 else "🟡")
        lines.append(f"  {mark} {it['from']}→{it['to']}：{it['count']} 次 · 成功率 {it['ok_rate']:.0f}%"
                     f" · 均耗 {it['avg_dur_ms']:.0f}ms")
    lines.append("（依据历史路径成败，选择更稳的执行路线）")
    return "\n".join(lines)


def edge_stat(key: str) -> Dict[str, float]:
    """读单条边的统计：样本数与 ok_rate（无数据返回 count=0, ok_rate=None）。"""
    _load()
    with _LOCK:
        w = _WEIGHTS.get(key)
    if not w or not w.get("count"):
        return {"count": 0, "ok_rate": None}
    cnt = int(w["count"])
    ok = int(w["ok"])
    return {"count": cnt, "ok_rate": round(ok / cnt, 3)}


def clear() -> None:
    with _LOCK:
        _WEIGHTS.clear()
    _persist()


_LAST_DECAY = 0.0  # 进程内衰减节流（最多每天跑一次）


def decay_stale(window_days: int = 30) -> int:
    """遗忘窗口：``fail>0`` 且 ``window_days`` 天内未成功走通的边，回弹其惩罚
    （补 ok 抵消历史 fail），避免 credit 降权长期累积成偏见。返回回弹边数。

    幂等：回弹后 ``fail`` 归零，后续不再触发；进程内最多每天执行一次（跨重启
    因 last_ok_ts 仍在，仅对仍陈旧且无成功的边生效，无害）。
    """
    global _LAST_DECAY
    now = time.time()
    if now - _LAST_DECAY < 86400:
        return 0
    _LAST_DECAY = now
    cutoff = now - window_days * 86400
    n = 0
    with _LOCK:
        for key, w in _WEIGHTS.items():
            if w.get("fail", 0) > 0 and (w.get("last_ok_ts", 0) or 0) < cutoff:
                # 回弹：补 ok 抵消历史 fail，ok_rate 回到中性（惩罚作废）
                w["ok"] += w["fail"]
                w["fail"] = 0
                n += 1
        if n:
            _persist()
    return n


# ============================================================================
# M1 —— 边会挑路（决策点信用表）
# ============================================================================

def decision_record(dp: str, choice: str, ok: bool) -> None:
    """记一条软决策点的结果：决策点 ``dp`` 选了 ``choice``，成败 ``ok``。

    由 credit.reinforce_success（成功）/ penalize_edges（unfinished 失败）在任务
    结束时调用；同一任务只记一次（调用方保证幂等）。
    """
    if not dp or not choice:
        return
    _load()
    with _LOCK:
        d = _DECISIONS.setdefault(dp, {})
        c = d.setdefault(choice, {"count": 0, "ok": 0, "fail": 0, "last_ts": 0.0})
        c["count"] += 1
        c["ok"] += 1 if ok else 0
        c["fail"] += 0 if ok else 1
        c["last_ts"] = time.time()
        _persist()


def decision_stat(dp: str, choice: str) -> Dict[str, Any]:
    """读单条决策选项的统计：样本数与 ok_rate（无数据 count=0, ok_rate=None）。"""
    _load()
    with _LOCK:
        c = _DECISIONS.get(dp, {}).get(choice)
        if not c or not c.get("count"):
            return {"count": 0, "ok_rate": None}
        cnt = int(c["count"])
        ok = int(c["ok"])
        return {"count": cnt, "ok_rate": round(ok / cnt, 3)}


def best_choice(dp: str, choices: List[str], min_samples: int = 3,
                 margin: float = 0.15) -> Optional[str]:
    """滞回选择：样本 >= min_samples 且优势 > margin 才推荐非默认选项；否则 None（走默认）。

    防振荡三重保险：
      - 最小样本：选项样本不足 min_samples 不学习；
      - 优势阈值：最优与次优 ok_rate 差 < margin 不切换（滞回）；
      - 冷却：距上次切换 < _COOLDOWN（10 分钟）不再切换。
    命中切换时写回 last_switch 并落盘。返回推荐选项或 None（调用方用默认）。
    """
    _load()
    with _LOCK:
        d = _DECISIONS.get(dp, {})
        scored = []
        for ch in choices:
            c = d.get(ch)
            if c and c.get("count", 0) >= min_samples:
                scored.append((ch, c["ok"] / c["count"], c["count"]))
        if not scored:
            return None
        scored.sort(key=lambda x: -x[1])
        best_ch, best_rate = scored[0][0], scored[0][1]
        if len(scored) >= 2 and (best_rate - scored[1][1]) < margin:
            return None  # 优势不足，不横跳
        default = _DECISION_DEFAULTS.get(dp)
        if best_ch == default:
            return None  # 推荐项恰是默认，无需切换
        if time.time() - _LAST_SWITCH.get(dp, 0.0) < _COOLDOWN:
            return None  # 冷却中，不切换
        _LAST_SWITCH[dp] = time.time()
        _persist()
        return best_ch


def decision_summary(dp: str) -> str:
    """单决策点信用汇总（日志/前端文本）。"""
    _load()
    with _LOCK:
        d = _DECISIONS.get(dp, {})
        if not d:
            return ""
        lines = [f"[突触决策·{dp}]"]
        for ch, c in d.items():
            cnt = int(c.get("count", 0))
            ok = int(c.get("ok", 0))
            rate = round(ok / cnt * 100, 0) if cnt else 0
            lines.append(f"  {ch}: {cnt}次 · 成功率 {rate:.0f}%")
        return "\n".join(lines)


# ============================================================================
# M2 —— 路会缩短（高频成功路径自动压缩成捷径提示）
# ============================================================================

# 含写审批返回的路径不值得压缩（审批是安全闸门，行为不可复用为捷径）
_APPROVAL_HINTS = ("approve", "confirm", "review", "pending", "hitl", "human", "permission")


def _tool_names(messages: List[Dict[str, Any]]) -> List[str]:
    """从轨迹提取 assistant 工具调用名序列（去参数）。"""
    names: List[str] = []
    for m in messages or []:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls", []) or []:
                fn = tc.get("function", {}) if isinstance(tc, dict) else {}
                name = fn.get("name", "") if isinstance(fn, dict) else ""
                if name:
                    names.append(name)
    return names


def path_fingerprint(messages: List[Dict[str, Any]]) -> Optional[str]:
    """成功任务的工具调用序列指纹（去连续重复、截断前 5、含审批返回 None）。

    [http_get, http_get, db_query, write_file] -> "http_get|db_query|write_file"
    少于 2 个工具或含写审批类工具 -> None（不值得压缩）。
    """
    raw = _tool_names(messages)
    # 去连续重复（run-length 折叠）
    deduped: List[str] = []
    for n in raw:
        if not deduped or deduped[-1] != n:
            deduped.append(n)
    if len(deduped) < 2:
        return None
    if any(any(h in n.lower() for h in _APPROVAL_HINTS) for n in deduped):
        return None
    return "|".join(deduped[:5])


def path_record(fp: str, ok: bool, example: Optional[str] = None) -> None:
    """更新一条路径指纹的统计（固化 / 软回退 / 硬删）。

    写入：成功 -> count/ok+1，count>=5 且 ok_rate>=0.8 -> active=True（固化）。
    回退(软)：active 状态下 ok_rate 跌破 0.6 -> active=False。
    回退(硬)：active=False 后仍被失败命中 3 次 -> 从 path_stats 删除。
    """
    if not fp:
        return
    _load()
    with _LOCK:
        e = _PATH_STATS.setdefault(fp, {
            "count": 0, "ok": 0, "fail": 0, "last_ok_ts": 0.0,
            "active": False, "suppressed_fail": 0, "example": "",
        })
        was_active = e.get("active", False)
        e["count"] += 1
        if ok:
            e["ok"] += 1
            e["last_ok_ts"] = time.time()
            if example and not e["example"]:
                e["example"] = str(example)[:80]
            rate = e["ok"] / e["count"]
            if e["count"] >= 5 and rate >= 0.8:
                e["active"] = True
            e["suppressed_fail"] = 0
        else:
            e["fail"] += 1
            rate = e["ok"] / e["count"] if e["count"] else 0
            if e["active"]:
                if rate < 0.6:
                    e["active"] = False
                e["suppressed_fail"] = 0
            else:
                e["suppressed_fail"] += 1
                if e["suppressed_fail"] >= 3:
                    # 硬删：先撤回关联记忆（M3 跨会话），再移除路径统计
                    _retract_path_memory(e)
                    _PATH_STATS.pop(fp, None)
                    _persist()
                    return
    # M3：固化状态变化 → 同步记忆库（固化写、回退撤）
    _sync_path_memory(fp, e, was_active)
    _persist()


def active_shortcuts(limit: int = 3) -> List[Dict[str, Any]]:
    """当前固化（active）的捷径列表，按使用次数降序。供 M2 注入使用。"""
    _load()
    out: List[Dict[str, Any]] = []
    for fp, e in _PATH_STATS.items():
        if e.get("active"):
            cnt = int(e.get("count", 0))
            ok = int(e.get("ok", 0))
            rate = round(ok / cnt * 100) if cnt else 0
            out.append({"path": fp, "count": cnt, "ok_rate": rate,
                        "example": e.get("example", "")})
    out.sort(key=lambda x: -x["count"])
    return out[:limit]


def shortcut_prompt(limit: int = 3) -> str:
    """M2 捷径注入提示文本（graph_runtime.llm_node 经验段拼接用）。无捷径返回空。"""
    items = active_shortcuts(limit)
    if not items:
        return ""
    lines = ["[捷径] 此类任务历史高效路径（如适用请直接走此路径，减少无效探索）："]
    for it in items:
        arrows = it["path"].replace("|", " → ")
        suffix = f"：{it['example']}" if it["example"] else ""
        lines.append(f"  • {arrows}（{it['count']}次 · 成功率 {it['ok_rate']}%）{suffix}")
    return "\n".join(lines)


# ---- M3 记忆即图拓扑：固化捷径 → 记忆库（跨会话存活 + 进入 score 衰减/淘汰生命周期）----
# Learnable Synapse Graph 与 memory_store 解耦：本模块不做记忆库依赖，仅暴露可选钩子，
# 由 agent_engine 在 enable_synapse_routing 时注入 MemoryStore（灰度默认关）。
_MEMORY_STORE = None  # 可选：agent_engine 注入的 MemoryStore；None=关闭 M3 记忆写入


def set_memory_store(store) -> None:
    """注入记忆库（M3 跨会话）。传 None 表示关闭 M3 记忆写入（灰度默认关）。"""
    global _MEMORY_STORE
    _MEMORY_STORE = store


def memory_enabled() -> bool:
    """M3 记忆写入是否已启用（记忆库已注入）。供 graph_runtime 注入侧门控。"""
    return _MEMORY_STORE is not None


def _path_memory_content(fp: str, e: Dict[str, Any]) -> str:
    """固化捷径 → 记忆库内容的文本（M3 跨会话）。含语义样例，便于相似任务检索命中。"""
    arrows = fp.replace("|", "→")
    cnt = int(e.get("count", 0))
    ok = int(e.get("ok", 0))
    rate = round(ok / cnt * 100) if cnt else 0
    ex = e.get("example", "")
    suffix = f"：{ex}" if ex else ""
    return f"[突触捷径] 高效任务路径 {arrows}（成功率 {rate}%，{cnt} 次走通）{suffix}"


def _retract_path_memory(e: Dict[str, Any]) -> None:
    """M3：硬删/回退时撤回关联记忆（记忆库侧同步）。"""
    if _MEMORY_STORE is None:
        return
    _mid = e.get("_mem_id")
    if _mid is not None:
        try:
            _MEMORY_STORE.retract(_mid)
        except Exception:  # noqa: BLE001
            pass


def _sync_path_memory(fp: str, e: Dict[str, Any], was_active: bool) -> None:
    """M3：固化状态变化时同步记忆库（固化→写入 skill 记忆；回退→撤回）。

    - 路径首次固化（was_active=False → active=True）：写一条 source='synapse' 的
      skill 记忆，记下 _mem_id，使捷径跨会话存活并进入 score 衰减/淘汰生命周期。
    - 软回退（active=True → False）：撤回该记忆（与 path_stats 状态保持一致）。
    - 硬删由调用方显式 _retract_path_memory 后 pop，不在此处理。
    """
    if _MEMORY_STORE is None:
        return
    now_active = bool(e.get("active"))
    mem_id = e.get("_mem_id")
    if now_active and not was_active and mem_id is None:
        try:
            mid = _MEMORY_STORE.add("skill", _path_memory_content(fp, e),
                                    importance=4, source="synapse")
            if mid > 0:
                e["_mem_id"] = mid
        except Exception:  # noqa: BLE001
            pass
    elif not now_active and was_active and mem_id is not None:
        _retract_path_memory(e)
        e.pop("_mem_id", None)
