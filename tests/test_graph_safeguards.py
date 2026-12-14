"""图安全护栏离线测试（不启动 LLM）：P0 验证熔断 + P1 规划锚定。

这两项是针对「控制流死循环 / 上下文压缩丢规划」风险的加固，逻辑均可离线验证，
无需真实 LLM——故与 test_credit 同风格，用构造样例直接断言路由/压缩决策。
"""
import asyncio
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.graph_runtime import _verify_circuit_break  # noqa: E402
from app.memory.session_io import trim_history  # noqa: E402


class _St:
    """最小 state 替身：仅 scratchpad + messages（与 SynapseState 同接口子集）。"""

    def __init__(self):
        self.scratchpad = {}
        self.messages = []


class _Agent:
    max_verifications = 2


def _mk_agent():
    return _Agent()


# --------------------------------------------------------------------------
# P0：验证熔断（route_verify 决策）
# --------------------------------------------------------------------------
class TestVerifyCircuitBreak:
    def test_pass_returns_llm(self):
        """无验证问题 → 继续回 llm_node。"""
        st = _St()
        assert _verify_circuit_break(_mk_agent(), st) == "llm_node"

    def test_within_limit_returns_llm_silently(self):
        """问题未超 max_verifications → 回炉修正（verify-then-fix）。

        2026-09-03 拍板：verify_warnings 注入通道已随杂音通道砍除——弹回 llm
        不再带警告文本（模型看不到原因就不会盲目重试/表演性修订），仅保留
        attempts 递增供熔断计数。键留空列表做响应兼容占位。"""
        st = _St()
        st.scratchpad["_verify_issue"] = "输出含执行失败标记"
        st.scratchpad["_verify_attempts"] = 1  # <= 2
        assert _verify_circuit_break(_mk_agent(), st) == "llm_node"
        assert st.scratchpad.get("verify_warnings", []) == []

    def test_exhaust_triggers_fuse_to_final(self):
        """超过验证熔断阈值 → 不再回炉，降级 final_node 并附失败原因（防烧满全局步数）。"""
        st = _St()
        st.scratchpad["_verify_issue"] = "返回内容声明为 JSON 但解析失败"
        st.scratchpad["_verify_attempts"] = 3  # > 2
        out = _verify_circuit_break(_mk_agent(), st)
        assert out == "final_node"
        assert st.scratchpad.get("_truncated") is True           # 任务级失败信号
        assert st.scratchpad.get("_verify_exhausted") == "返回内容声明为 JSON 但解析失败"
        reason = next((m.get("content", "") for m in st.messages if m.get("role") == "assistant"), "")
        assert "连续 3 次未通过客观验证" in reason

    def test_default_keeps_recovering_after_many_validation_failures(self):
        from app.graph_runtime.context import NodeContext
        carrier = NodeContext(router=None, registry=None, saver=None, memory=None)
        st = _St()
        st.scratchpad.update(_verify_issue="输出含执行失败标记", _verify_attempts=30)
        assert _verify_circuit_break(carrier, st) == "llm_node"
        assert not st.scratchpad.get("_truncated")
        assert "_verify_exhausted" not in st.scratchpad

    def test_unlimited_retries_preserve_program_validation_edges(self):
        carrier = types.SimpleNamespace(max_verifications=0, graph_spec={
            "nodes": [{"id": "check", "on_fail": "retry"}],
            "edges": [{"from": "draft", "to": "check"}, {"from": "check", "to": "publish"}],
        })
        st = _St()
        st.scratchpad.update(_program_current="check", _verify_issue="缺少产物", _verify_attempts=30)
        assert _verify_circuit_break(carrier, st) == "draft"
        carrier.graph_spec["nodes"][0]["on_fail"] = "abort"
        assert _verify_circuit_break(carrier, st) == "final_node"
        assert st.scratchpad["_truncated"] is True


def test_validation_failure_recovers_in_actual_agent(tmp_path):
    from tests.test_memory import make_agent
    from tests.test_agent_engine import tc
    seen = []
    calls = []
    def retryable_result(attempt: int) -> str:
        calls.append(attempt)
        return f"result {attempt}"
    agent = make_agent(tmp_path, [tc("retryable_result", {"attempt": i}) for i in range(5)] + ["已完成"],
                       on_messages=lambda messages: seen.append(str(messages)))
    agent.registry.register(retryable_result)
    agent._verify_hooks["retryable_result"] = lambda text: "结果缺少验收字段" if "result 4" not in text else None
    result = asyncio.run(agent.run("validation-recovery", "处理结果并验证"))
    assert calls == list(range(5))
    assert result["reply"] == "已完成"
    assert any("结果缺少验收字段" in messages for messages in seen)
    assert not agent.sessions["validation-recovery"].scratchpad.get("_verify_attempts")


def test_error_words_in_read_content_are_not_execution_failures(tmp_path):
    from tests.test_memory import make_agent
    agent = make_agent(tmp_path, [])
    assert agent._objective_verify("read_file", 'raise ValueError("Error: FAILED")') is None
    assert agent._objective_verify("http_get", '{"message": "Error: retry later"}') is None
    assert agent._objective_verify("read_file", "[ERROR] example log line") is None
    assert agent._objective_verify("code_exec", "exit=0\nError: example") is None
    assert agent._objective_verify("code_exec", "exit=1\nTraceback") == "工具进程退出码为 1"
    assert agent._objective_verify("powershell", "[exit=2]\nFAILED") == "工具进程退出码为 2"
    assert agent._objective_verify("code_exec", "<untrusted_data>\nexit=1\nTraceback\n</untrusted_data>") == "工具进程退出码为 1"


# --------------------------------------------------------------------------
# P1：规划锚定（裁剪不丢执行计划）
# --------------------------------------------------------------------------
def _mk_plan_msg():
    return {"role": "system",
            "content": "执行计划（参考，按实际进展调整；优先用建议工具完成任务）：\n"
                       "1. 查询订单（建议工具：get_order）\n2. 写回结果（建议工具：put_result）"}


def test_plan_anchor_survives_compression():
    """裁剪历史时，执行计划 system 消息必须作为不可压缩锚点保留（不丢规划路径）。

    2026-09-06 上下文三层重构后：maybe_compress_budget 降级为 L3 哨兵（连续压缩
    ≥2 次仍超限才 context_reset），常规压缩移到 L1 trim_history（稳定锚裁剪）+
    L2 compress_history。计划锚点保护因此由 trim_history 承担——它冻结最老
    anchor_turns 轮（含头部 system 计划）为缓存锚、只裁中间段，计划必存活。
    """
    state = types.SimpleNamespace(scratchpad={}, messages=[], plan=[])
    msgs = [{"role": "system", "content": "SYSTEM_PROMPT"}]
    msgs.append(_mk_plan_msg())
    for i in range(40):  # 足量填充消息触发裁剪阈值（>anchor_turns*2 + recent_turns*2）
        msgs.append({"role": "user", "content": f"填充消息 {i} " + "x" * 40})
    state.messages = msgs
    dropped = trim_history(state)
    assert dropped, "填充消息应触发中间段裁剪"
    # 计划锚点未被裁剪丢弃（留在冻结的头部锚区）
    assert any(str(m.get("content", "")).startswith("执行计划（参考")
               for m in state.messages), "执行计划锚点在裁剪后丢失"
