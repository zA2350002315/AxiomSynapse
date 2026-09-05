# -*- coding: utf-8 -*-
"""拒绝检测（机制层）：模型短句拒绝但未尝试工具 → 纠正重答一次。"""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent_engine import _is_refusal, _session_used_tools, REFUSAL_NUDGE  # noqa: E402
from app import graph_runtime as _gr  # noqa: E402
from synapse_agent.core import SynapseState  # noqa: E402
from tests.test_memory import make_agent  # noqa: E402


class TestIsRefusal:
    """拒绝短语判定：短句拒绝命中、长解释不误伤。"""

    def test_short_refusal_matches(self):
        assert _is_refusal("这个我做不到")
        assert _is_refusal("抱歉，我无法完成这个任务")
        assert _is_refusal("我看不到你的界面，没法评价")
        assert _is_refusal("我没有这个功能")

    def test_long_explanation_not_refusal(self):
        """长回复（解释/方案）不算拒绝——避免误伤真实受限场景。"""
        long_txt = ("这个任务我无法直接完成，因为缺少 API 权限。"
                    "但可以换个思路：先用 http_get 拉取公开数据，再本地分析，"
                    "如果数据源可用就继续，不可用就换 tavily_search 兜底。") * 20
        assert len(long_txt) > 400
        assert not _is_refusal(long_txt)
        assert not _is_refusal("正常回答内容")

    def test_empty_not_refusal(self):
        assert not _is_refusal("")


class TestRefusalCorrection:
    """llm_node 集成：拒绝 → 纠正重答；有工具尝试/子图/二次拒绝不纠正。"""

    def test_refusal_triggers_retry(self, tmp_path, monkeypatch):
        """短句拒绝（无工具尝试）→ 自动纠正重答，最终回复为第二次内容。

        nudge 预算需 > 0（默认 0=只打标放行，2026-09-03 拍板）——monkeypatch 重开。"""
        monkeypatch.setattr(_gr, "_QUALITY_NUDGE_LIMIT", 2)
        seen = []
        agent = make_agent(tmp_path, ["这个我做不到，没有工具能处理", "好的，我来完成"],
                           on_messages=lambda m: seen.append(list(m)))
        r = asyncio.run(agent.run("rf1", "帮我看看这个"))
        assert "好的，我来完成" in r.get("reply", "")
        # 对话历史不应残留第一次的错误拒绝（assistant 消息只应有最终回复）
        hist = "".join(str(m.get("content", "")) for batch in seen
                       for m in batch if m.get("role") == "assistant")
        assert "这个我做不到" not in hist
        # 纠正提示注入过（system 消息出现引擎提示）
        all_sys = "".join(str(m.get("content", "")) for batch in seen
                          for m in batch if m.get("role") == "system")
        assert "引擎提示" in all_sys

    def test_no_refusal_no_retry(self, tmp_path):
        """正常回复 → 不注入纠正提示、不重答。"""
        seen = []
        agent = make_agent(tmp_path, ["正常回答"],
                           on_messages=lambda m: seen.append(list(m)))
        asyncio.run(agent.run("rf2", "你好"))
        all_sys = "".join(str(m.get("content", "")) for batch in seen
                          for m in batch if m.get("role") == "system")
        assert "引擎提示" not in all_sys
        assert "正常回答" in agent.sessions["rf2"].messages[-1].get("content", "")

    def test_refusal_after_tools_not_corrected(self, tmp_path):
        """已尝试过工具仍说做不到（真实受限）→ 不纠正，尊重结果。"""
        seen = []
        agent = make_agent(tmp_path, [
            {"id": "c1", "function": {"name": "http_get",
                                      "arguments": '{"url": "https://a.com"}'}},
            "仍然无法获取，我做不到",
        ], on_messages=lambda m: seen.append(list(m)))
        r = asyncio.run(agent.run("rf3", "抓取"))
        # http_get 真实执行（沙箱网络受限会失败）→ tool 消息存在 → 已尝试工具 → 不纠正
        assert "做不到" in r.get("reply", "")
        all_sys = "".join(str(m.get("content", "")) for batch in seen
                          for m in batch if m.get("role") == "system")
        assert "引擎提示" not in all_sys  # 有工具尝试 → 不纠正

    def test_refusal_twice_not_looped(self, tmp_path, monkeypatch):
        """连续拒绝 → 只纠正一次后放行（防死循环）；第二次拒绝被尊重。"""
        monkeypatch.setattr(_gr, "_QUALITY_NUDGE_LIMIT", 2)
        agent = make_agent(tmp_path, ["做不到", "还是做不到"])
        r = asyncio.run(agent.run("rf4", "任务"))
        assert "还是做不到" in r.get("reply", "")  # 二次拒绝放行，未第三次重试

    def test_session_used_tools_helper(self):
        st = SynapseState(thread_id="t", messages=[{"role": "user", "content": "x"}])
        assert not _session_used_tools(st)
        st.messages.append({"role": "tool", "tool_call_id": "a", "content": "r"})
        assert _session_used_tools(st)

    def test_nudge_text(self):
        assert "工具" in REFUSAL_NUDGE
        assert "先尝试" in REFUSAL_NUDGE


# ---------- 幻觉提醒（行为检测：未调工具 + 查询类 + 具体断言 → 软核实） ----------
class TestHallucinationNudge:
    """模型未调工具就断言具体数值/状态 → 提醒核实（软性，常识免查）。"""

    def test_asserts_specifics_detection(self):
        from app.agent_engine import _asserts_specifics
        # 注：超常见单位（%、使用率、个/次/天…）刻意排除，避免软提示高频误触发
        for r in ["D 盘剩余空间 120GB", "当前温度 25°C", "端口 8080 被占用",
                  "C:/Users/test/config.json 存在"]:
            assert _asserts_specifics(r), r
        for r in ["1+1=2", "太阳从东方升起", "已完成任务", "很抱歉帮不了你",
                  "CPU 使用率 78%"]:
            assert not _asserts_specifics(r), r

    def test_query_request_detection(self):
        from app.agent_engine import _is_query_request
        for q in ["帮我查一下 D 盘剩余空间", "今天天气怎么样", "看看当前目录"]:
            assert _is_query_request(q), q

    def test_nudge_triggered(self, tmp_path, monkeypatch):
        """查询类请求 + 模型直接断言数值（未调工具）→ 注入硬门拦截重答（v2 配额制）。

        nudge 预算需 > 0（默认 0=只打标放行）——monkeypatch 重开。"""
        monkeypatch.setattr(_gr, "_QUALITY_NUDGE_LIMIT", 2)
        seen = []
        agent = make_agent(tmp_path, ["D 盘剩余空间 120GB，E 盘 200GB", "好的，我核实一下"],
                           on_messages=lambda m: seen.append(list(m)))
        r = asyncio.run(agent.run("hal1", "帮我查一下 D 盘和 E 盘的剩余空间"))
        all_sys = "".join(str(m.get("content", "")) for batch in seen
                          for m in batch if m.get("role") == "system")
        assert "引擎拦截" in all_sys  # 幻觉硬门拦截注入（v2：HALLUCINATION_NUDGE_HARD）
        assert "好的，我核实一下" in r.get("reply", "")

    def test_simple_qna_not_nudged(self, tmp_path):
        """常识/计算问答（无单位断言）→ 不拦截。"""
        seen = []
        agent = make_agent(tmp_path, ["1+1=2"],
                           on_messages=lambda m: seen.append(list(m)))
        asyncio.run(agent.run("hal2", "1+1 等于几"))
        all_sys = "".join(str(m.get("content", "")) for batch in seen
                          for m in batch if m.get("role") == "system")
        assert "引擎拦截" not in all_sys

    def test_after_tool_use_not_nudged(self, tmp_path):
        """已调用工具（有 tool 消息）→ 不再拦截（信息来自工具，可信）。"""
        seen = []
        agent = make_agent(tmp_path, [
            {"id": "c1", "function": {"name": "http_get",
                                      "arguments": '{"url": "https://a.com"}'}},
            "D 盘剩余空间 120GB",
        ], on_messages=lambda m: seen.append(list(m)))
        asyncio.run(agent.run("hal3", "帮我查一下 D 盘剩余空间"))
        all_sys = "".join(str(m.get("content", "")) for batch in seen
                          for m in batch if m.get("role") == "system")
        assert "引擎拦截" not in all_sys  # 工具已参与 → 断言可信，不拦截
