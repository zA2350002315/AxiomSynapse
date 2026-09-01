"""消息级用户反馈（点赞/点踩）：落库 + 学习闭环。

存储：feedback.jsonl 追加式 JSONL（每行一条，损坏行容忍跳过）；内存只保留
``(thread_id, msg_index)`` 的最新裁决供计数/查询。文件走 SA_FEEDBACK_DB 环境变量
可覆盖（测试隔离用），默认落项目根并加入 .gitignore。

学习闭环（复用信用归因既有模式，与引擎 finalize 失败路径同构）：
- **点踩** = 用户裁决的失败信号：对该 thread 的消息轨迹跑
  ``credit.analyze_trajectory(reward=0)`` → 命中启发式则按其归因降权突触边，
  未命中则兜底归因 ``llm_node>final_node``（用户踩的就是 final_node 产出的答复）
  → 沉淀 lesson（``[归因:user_dislike]``）；同类教训反复（score>=4）升级为强制规则。
- **点赞**：仅落库，不重复强化——引擎 finalize 成功路径已把路径/决策记为 ok。
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional

_FILE = os.environ.get("SA_FEEDBACK_DB") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "feedback.jsonl"
)
_LOCK = threading.RLock()
_LATEST: Dict[str, Dict[str, Any]] = {}  # "tid|idx" -> 最新裁决条目
_LOADED = False


def _load() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    try:
        with open(_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue  # 损坏行容忍：跳过
                _LATEST[f"{e.get('thread_id')}|{e.get('msg_index')}"] = e
    except FileNotFoundError:
        pass
    except Exception:
        pass  # 读失败降级为空表（不阻塞反馈写入）


def _append(e: Dict[str, Any]) -> None:
    with open(_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")


def record(thread_id: str, msg_index: int, verdict: str,
           content: str = "", model: str = "") -> Dict[str, Any]:
    """落一条反馈（同 thread+index 重复反馈=改判，最新裁决覆盖计数）。"""
    e = {
        "thread_id": str(thread_id),
        "msg_index": int(msg_index),
        "verdict": verdict,
        "content": str(content or "")[:500],
        "model": str(model or ""),
        "ts": int(time.time()),
    }
    with _LOCK:
        _load()
        _LATEST[f"{e['thread_id']}|{e['msg_index']}"] = e
        _append(e)
    return e


def counts() -> Dict[str, int]:
    with _LOCK:
        _load()
        up = sum(1 for e in _LATEST.values() if e.get("verdict") == "up")
        down = sum(1 for e in _LATEST.values() if e.get("verdict") == "down")
    return {"up": up, "down": down}


def recent(limit: int = 50) -> List[Dict[str, Any]]:
    with _LOCK:
        _load()
        es = sorted(_LATEST.values(), key=lambda x: x.get("ts", 0), reverse=True)
    return es[: max(1, int(limit))]


# ---------------------------------------------------------------------------
# 学习闭环
# ---------------------------------------------------------------------------

def to_credit_messages(thread_messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把前端会话消息（assistant 带 tools[] 摘要）转成 credit 归因需要的 wire 形状。

    前端存储没有 tool_calls/tool 角色，只有 `tools:[{name,args,ok,dur}]` 摘要；
    这里按顺序合成 assistant.tool_calls + role:"tool" 配对消息，让
    ``credit.extract_tool_calls`` 能读到调用序列与成败（result_head 用成败标记）。
    """
    out: List[Dict[str, Any]] = []
    for m in thread_messages or []:
        role = m.get("role")
        content = m.get("content", "")
        if role == "user":
            out.append({"role": "user", "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)})
        elif role == "assistant":
            out.append({"role": "assistant", "content": content if isinstance(content, str) else ""})
            for i, t in enumerate(m.get("tools") or []):
                cid = f"fb_{len(out)}_{i}"
                out.append({
                    "role": "assistant",
                    "tool_calls": [{
                        "id": cid,
                        "function": {"name": t.get("name", ""), "arguments": json.dumps(t.get("args") or {}, ensure_ascii=False)},
                    }],
                })
                out.append({
                    "role": "tool",
                    "tool_call_id": cid,
                    "content": ("ok: 执行成功" if t.get("ok") else "error: 执行失败") + f" ({t.get('dur') or 0}ms)",
                })
    return out


def apply_learning(verdict: str, messages: List[Dict[str, Any]],
                   thread_id: str = "", memory: Optional[Any] = None) -> Dict[str, Any]:
    """把用户反馈喂进学习闭环，返回报告（供 API 响应展示归因结果）。

    点踩：失败归因 + 突触降权 + lesson 沉淀（启发式未命中时兜底归因 final_node）。
    点赞：仅落库（引擎 finalize 成功路径已强化，重复记账被 _SEEN 幂等挡掉也无意义）。
    """
    out: Dict[str, Any] = {"verdict": verdict, "attributed": False, "lesson": False, "edges": []}
    try:
        from app import credit
        r = credit.analyze_trajectory(messages or [], 0.0 if verdict == "down" else 1.0)
    except Exception:
        return out  # 归因失败不阻塞反馈落库

    if verdict != "down":
        return out

    edges = list(r.get("penalize_edges") or [])
    if not edges:
        # 启发式未命中：用户踩的是 final_node 产出的答复本身，兜底归因到收尾边
        edges = ["llm_node>final_node"]
        r["error_type"] = r.get("error_type") or "user_dislike"
        r["suggestion"] = r.get("suggestion") or (
            "用户对回答点了踩：优先核对问题意图，给出可验证的答复"
            "（引用工具结果而不是凭记忆断言）"
        )
    try:
        credit.penalize_edges(edges, note="user_feedback", error_type=r.get("error_type"))
        out["edges"] = edges
        out["attributed"] = True
    except Exception:
        pass

    if memory is not None and r.get("suggestion"):
        try:
            memory.add("lesson", f"[归因:user_dislike] {r['suggestion']}", importance=3)
            out["lesson"] = True
            try:
                from app import rules
                same = [m for m in memory.all()
                        if m["kind"] == "lesson" and "[归因:user_dislike]" in m["content"]]
                if same and same[0].get("score", 0) >= 4:
                    rules.add(r["suggestion"], error_type="user_dislike")
                    out["rule_upgraded"] = True
            except Exception:
                pass  # 规则升级失败不影响主流程
        except Exception:
            pass
    return out
