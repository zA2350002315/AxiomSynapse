"""消息反馈（点赞/点踩）学习闭环测试：落库 + 信用归因 + lesson 沉淀。

feedback 走独立 JSONL（SA_FEEDBACK_DB 指向临时目录），不碰生产 feedback.jsonl；
learning 侧复用 credit.analyze_trajectory（真实归因函数，零 LLM）。
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import feedback  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_feedback_db(tmp_path, monkeypatch):
    monkeypatch.setattr(feedback, "_FILE", str(tmp_path / "feedback.jsonl"))
    monkeypatch.setattr(feedback, "_LATEST", {})
    monkeypatch.setattr(feedback, "_LOADED", False)
    # rules 库落在项目根固定路径且会注入 system prompt，测试必须隔离，否则单测会
    # 往生产规则库写条目（2026-09-01 实测污染过一次）。不改变被测行为，只换落盘位置。
    from app import rules as rules_lib
    monkeypatch.setattr(rules_lib, "RULES_PATH", tmp_path / "rules.json")
    yield


# ---------- 落库 ----------

def test_record_and_counts():
    feedback.record("t1", 0, "up", content="好回答")
    feedback.record("t1", 1, "down", content="编造了")
    c = feedback.counts()
    assert c == {"up": 1, "down": 1}


def test_record_same_slot_overwrites():
    """同 thread+index 改判：最新裁决覆盖计数（先 up 后 down → up 清零）。"""
    feedback.record("t1", 0, "up")
    feedback.record("t1", 0, "down")
    assert feedback.counts() == {"up": 0, "down": 1}


def test_record_persists_jsonl(tmp_path):
    feedback.record("t1", 0, "up", content="好回答")
    lines = (tmp_path / "feedback.jsonl").read_text(encoding="utf-8").strip().splitlines()
    e = json.loads(lines[0])
    assert e["thread_id"] == "t1" and e["verdict"] == "up" and e["content"] == "好回答"


def test_recent_sorted_by_ts_desc():
    feedback.record("t1", 0, "up")
    feedback.record("t1", 1, "down")
    es = feedback.recent(10)
    assert len(es) == 2 and es[0]["ts"] >= es[1]["ts"]


# ---------- 学习闭环 ----------

def _fake_memory():
    class Mem:
        def __init__(self):
            self.items = []

        def add(self, kind, content, importance=1, **kw):
            self.items.append({"kind": kind, "content": content, "score": importance})

        def all(self):
            return self.items

    return Mem()


def _thread_with_failed_tool():
    """一次工具失败轨迹（合成后应被归因为 tool 策略错误）。"""
    return [
        {"role": "user", "content": "帮我查一下"},
        {"role": "assistant", "content": "", "tools": [
            {"name": "http_get", "args": {"url": "x"}, "ok": False, "dur": 10},
            {"name": "http_get", "args": {"url": "x"}, "ok": False, "dur": 10},
        ]},
        {"role": "assistant", "content": "查不到"},
    ]


def test_down_feedback_creates_lesson_and_penalizes():
    mem = _fake_memory()
    msgs = feedback.to_credit_messages(_thread_with_failed_tool())
    r = feedback.apply_learning("down", msgs, "t1", mem)
    assert r["attributed"] is True and r["edges"], "工具失败轨迹应有归因边"
    assert r["lesson"] is True
    assert any(m["kind"] == "lesson" and "[归因:" in m["content"] for m in mem.items)


def test_down_without_heuristic_hits_falls_back_to_final_edge():
    """无工具调用的普通对话点踩：兜底归因 llm_node>final_node + user_dislike lesson。"""
    mem = _fake_memory()
    msgs = [{"role": "user", "content": "1+1=?"},
            {"role": "assistant", "content": "等于3"}]
    r = feedback.apply_learning("down", msgs, "t1", mem)
    assert r["edges"] == ["llm_node>final_node"]
    assert r["lesson"] is True
    assert any("[归因:user_dislike]" in m["content"] for m in mem.items)


def test_up_feedback_does_not_penalize():
    mem = _fake_memory()
    msgs = feedback.to_credit_messages(_thread_with_failed_tool())
    r = feedback.apply_learning("up", msgs, "t1", mem)
    assert r["attributed"] is False and r["lesson"] is False


def test_same_lessons_upgrade_to_rule():
    """同类 user_dislike 教训反复（score>=4 = 2 次）→ 升级为强制规则。"""
    mem = _fake_memory()
    msgs = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}]
    feedback.apply_learning("down", msgs, "t1", mem)
    # 手动把首条 lesson 分数抬到 4（模拟已出现 2 次）
    mem.items[0]["score"] = 4
    r = feedback.apply_learning("down", msgs, "t2", mem)
    assert r.get("rule_upgraded") is True
