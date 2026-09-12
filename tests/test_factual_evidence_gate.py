"""收尾质量统一守门（_answer_quality_gate）离线测试（2026-08-31 重构）。

5 道门（拒绝 / 事实无证据 / 计划未完 / 未引用工具结果 / 泄露工具输出）合并为单道门：
- 一次跑全部检测、合并成一条 nudge、共享一个重试预算 _QUALITY_NUDGE_LIMIT；
- 预算用尽对仍失败项打标放行（事实→_unverified_answer / 计划→plan_incomplete），绝不静默。
纯函数决策，无需真实 LLM——与 test_graph_safeguards / test_plan_completion 同风格。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import graph_runtime as _gr  # noqa: E402
from app.graph_runtime import (  # noqa: E402
    _answer_quality_gate,
    _factual_evidence_issue,
    _QUALITY_NUDGE_LIMIT,
)


class _St:
    """最小 state 替身：仅 scratchpad + messages。"""

    def __init__(self, user_text: str = "", plan=None):
        self.scratchpad = {}
        self.plan = plan  # plan 已提升为显式字段（原 scratchpad["plan"]）
        self.tools_used = []


        self.messages = [{"role": "user", "content": user_text}] if user_text else []


FABRICATED = "你的电脑配置是：i5-14490F 处理器、32GB DDR5 内存、RTX 4080S 显卡、剩余 120GB 磁盘空间"
CHITCHAT = "好的喵，我明白啦～这就帮你处理！"
COMMONSENSE = "地球绕太阳公转一周大约 365 天。"
QUERY = "看看我现在电脑的配置是多少，硬件信息查一下"


def _mk_query_state():
    return _St(QUERY)


# ---------- 事实检测（纯函数）----------


def test_factual_trigger():
    """查询类 + 无工具 + 具体断言 → 检测为真。"""
    assert _factual_evidence_issue(_mk_query_state(), FABRICATED) is True


def test_factual_tools_used_passes():
    """本轮已调用过工具（有 tool 消息）→ 不触发。"""
    st = _mk_query_state()
    st.messages.append({"role": "tool", "tool_call_id": "a", "content": "r"})
    assert _factual_evidence_issue(st, FABRICATED) is False


def test_factual_non_query_passes():
    """非查询类请求（闲聊确认）→ 不触发，避免误伤。"""
    st = _St("继续吧，做得不错")
    assert _factual_evidence_issue(st, CHITCHAT) is False


def test_factual_commonsense_not_asserted():
    """常识数字（365 天）不命中强断言检测器 → 不触发。"""
    st = _St("地球绕太阳一圈多少天？")
    assert _factual_evidence_issue(st, COMMONSENSE) is False


def test_factual_subgraph_passes():
    """子图执行（fan-out）场景 → 不触发。"""
    st = _mk_query_state()
    st.scratchpad["_subgraph"] = True
    assert _factual_evidence_issue(st, FABRICATED) is False


def test_factual_declared_source_passes():
    """模型按出路显式声明来源（非实时/推算等）→ 合法出路，放行。"""
    st = _mk_query_state()
    declared = "你的电脑内存应该是 16GB（非实时查询结果，凭推算得出）。"
    assert _factual_evidence_issue(st, declared) is False


# ---------- 统一守门：共享预算 ----------


def test_gate_nudges_then_tags_on_exhaust(monkeypatch):
    """连续编造 → 共享预算内逐次 nudge，预算用尽后放行并标记 _unverified_answer。

    nudge 路径需要预算 > 0（默认 0=只打标，2026-09-03 拍板）——monkeypatch 重开。"""
    monkeypatch.setattr(_gr, "_QUALITY_NUDGE_LIMIT", 2)
    st = _mk_query_state()
    results = []
    for _ in range(_gr._QUALITY_NUDGE_LIMIT + 1):
        results.append(_answer_quality_gate(st, FABRICATED))
    # 前 _QUALITY_NUDGE_LIMIT 次是 nudge（含 "factual" issue）
    assert all("nudge" in r for r in results[:_gr._QUALITY_NUDGE_LIMIT]), results
    assert results[0]["issues"] == ["factual"]
    # 末次预算用尽：打标放行
    last = results[-1]
    assert last.get("exhausted") is True
    assert st.scratchpad["_unverified_answer"] is True
    assert st.scratchpad["_quality_nudges"] == _gr._QUALITY_NUDGE_LIMIT


def test_gate_default_budget_zero_tags_only():
    """默认预算 0（2026-09-03 拍板：nudge 反效）→ 检测即打标放行，绝不重试。"""
    st = _mk_query_state()
    r = _answer_quality_gate(st, FABRICATED)
    assert r["exhausted"] is True and r["issues"] == ["factual"]
    assert "nudge" not in r
    assert st.scratchpad["_unverified_answer"] is True
    assert "_quality_nudges" not in st.scratchpad


def test_gate_cleans_text_passes():
    """无问题的收尾 → 不触发（None），不污染 scratchpad。"""
    st = _mk_query_state()
    assert _answer_quality_gate(st, "好的喵~这就去查") is None
    assert "_quality_nudges" not in st.scratchpad


def test_gate_plan_tag_on_exhaust():
    """有计划待办 + 共享预算用尽 → 标记 plan_incomplete 放行。"""
    plan = [{"goal": "读 README", "expect_tools": ["read_text_file"], "done": False}]
    st = _St("帮我读 README", plan=plan)
    # 非查询类、无具体断言 → 事实门不触发，只剩 plan 门
    last = None
    for _ in range(_QUALITY_NUDGE_LIMIT + 1):
        last = _answer_quality_gate(st, "好的喵~这就去读")
    assert last.get("exhausted") is True
    assert last["tags"]["plan_incomplete"] == ["读 README"]


def test_gate_refusal_one_shot(monkeypatch):
    """拒绝式收尾只纠正一次（_refusal_addressed），真实受限不反复骚扰。"""
    monkeypatch.setattr(_gr, "_QUALITY_NUDGE_LIMIT", 2)
    st = _St("帮我处理下")
    # 第一次拒绝 → nudge，标记 _refusal_addressed
    r1 = _answer_quality_gate(st, "这个我做不到，没有工具能处理")
    assert "nudge" in r1 and "refusal" in r1["issues"]
    assert st.scratchpad.get("_refusal_addressed") is True
    # 第二次仍拒绝 → 拒绝项不再计入，无 issue → 放行
    r2 = _answer_quality_gate(st, "还是做不到")
    assert r2 is None


def test_gate_combined_issues_single_nudge(monkeypatch):
    """事实 + 计划同时未达标 → 一次 nudge 同时暴露两个问题（不再串行各占轮次）。"""
    monkeypatch.setattr(_gr, "_QUALITY_NUDGE_LIMIT", 2)
    plan = [{"goal": "读 README", "expect_tools": ["read_text_file"], "done": False}]
    st = _St(QUERY, plan=plan)
    r = _answer_quality_gate(st, FABRICATED)
    assert "nudge" in r
    assert set(r["issues"]) >= {"factual", "plan"}
    # 合并 nudge 同时含两门原提示词标记
    assert "引擎拦截" in r["nudge"]
    assert "不能收尾" in r["nudge"]
