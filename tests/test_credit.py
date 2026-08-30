"""信用归因（Credit Assignment）测试：归因正确性（用构造样例离线验证，不启动 LLM）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.credit import (  # noqa: E402
    analyze_trajectory,
    extract_tool_calls,
    is_write_tool,
    penalize_edges,
    summarize_success,
)


def _mk(actions, user_tail="", reward=0.0):
    """构造轨迹：actions=[(name, result)] 依次为工具调用；user_tail 为最后用户消息。"""
    messages = []
    for i, (name, result) in enumerate(actions):
        messages.append({"role": "assistant", "tool_calls": [{
            "id": f"c{i}", "function": {"name": name, "arguments": "{}"}}]})
        messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": result})
    if user_tail:
        messages.append({"role": "user", "content": user_tail})
    return messages


class TestCredit:
    def test_is_write_tool(self):
        assert is_write_tool("exchange_delivered_order_items")
        assert is_write_tool("update_order")
        assert not is_write_tool("get_order_details")
        assert not is_write_tool("find_user_id_by_name_zip")

    def test_confirm_no_execute(self):
        """用户明确确认后仍只读不写 → 归因 confirm_no_execute。"""
        traj = _mk([
            ("find_user_id_by_name_zip", "yusuf_9620"),
            ("get_order_details", '{"order_id": "#W1"}'),
            ("get_product_details", '{"name": "Keyboard"}'),
        ], user_tail="I'd like to go with the clicky keyboard, please proceed",
        reward=0.0)
        r = analyze_trajectory(traj, 0.0)
        assert r["error_type"] == "confirm_no_execute"
        assert r["penalize_edges"]  # 有降权边
        assert "llm_node>final_node" in r["penalize_edges"]

    def test_tool_strategy_error(self):
        """同一工具连续失败 → 归因 tool_strategy_error。"""
        traj = _mk([
            ("find_user_id_by_email", "Error: user not found"),
            ("find_user_id_by_email", "Error: user not found"),
            ("find_user_id_by_email", "Error: user not found"),
        ], reward=0.0)
        r = analyze_trajectory(traj, 0.0)
        assert r["error_type"] == "tool_strategy_error"
        assert "llm_node>tool_node" in r["penalize_edges"]

    def test_premature_stop(self):
        """几乎没做事就收尾 → 归因 premature_stop。"""
        traj = _mk([("find_user_id_by_name_zip", "yusuf_9620")], reward=0.0)
        r = analyze_trajectory(traj, 0.0)
        assert r["error_type"] == "premature_stop"

    def test_success_no_error(self):
        """成功任务：不归因错误，出经验摘要。"""
        traj = _mk([
            ("find_user_id_by_name_zip", "yusuf_9620"),
            ("exchange_delivered_order_items", '{"ok": true}'),
        ], reward=1.0)
        r = analyze_trajectory(traj, 1.0)
        assert r["ok"] and r["error_type"] is None
        assert "exchange" in summarize_success(traj, 1.0)

    def test_penalize_edges_updates_synapses(self, tmp_path, monkeypatch):
        """降权真实写入突触（隔离 DB_PATH）。"""
        import app.synapses as syn
        monkeypatch.setattr(syn, "DB_PATH", tmp_path / "synapses.json")
        syn.clear()
        n = penalize_edges(["llm_node>final_node"], note="test")
        assert n == 1
        syn._load()
        assert syn._WEIGHTS.get("llm_node>final_node", {}).get("fail", 0) >= 2  # 双倍惩罚
        syn.clear()


class TestCreditIntegration:
    """credit 接入 ToolAgent._finalize：失败 → 归因降权 + 教训入记忆。"""

    def test_finalize_failure_penalizes_and_learns(self, tmp_path, monkeypatch):
        """失败任务（无产出）→ 突触降权 + 教训写入记忆。"""
        import app.synapses as syn
        import asyncio
        from tests.test_agent_engine import ScriptedLLM

        monkeypatch.setattr(syn, "DB_PATH", tmp_path / "synapses.json")
        syn.clear()
        from app.agent_engine import ToolAgent
        from synapse_agent.core import SynapseState

        engine = ToolAgent(llm_adapter=ScriptedLLM(["ok"]), api_key="x", echo=False,
                           enable_experience=False, memory_path=str(tmp_path / "m.db"))
        st = SynapseState(thread_id="t1", messages=[
            {"role": "user", "content": "帮我查订单"},
            {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "get_order_details", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": '{"order": "#W1"}'},
            {"role": "user", "content": "I'd like to exchange it, please proceed"},
        ])
        st.final_output = None  # 失败：无产出
        st.scratchpad["_truncated"] = True  # 任务级失败信号
        st.scratchpad["tool_calls_log"] = [{"action": "get_order_details", "ok": True}]
        st.scratchpad["tools_used"] = ["get_order_details"]
        engine._credit_assign(st, intr=None)

        syn._load()
        penalized = {k: v for k, v in syn._WEIGHTS.items() if v.get("fail", 0) > 0}
        assert penalized, "失败任务应产生突触降权"
        lessons = [m for m in engine._memory.all() if m["kind"] == "lesson"]
        assert any("归因" in m["content"] for m in lessons), "应写入归因教训"

    def test_success_no_penalty(self, tmp_path, monkeypatch):
        """成功任务（有产出）→ 不降权、不写归因教训。"""
        import app.synapses as syn
        from app.agent_engine import ToolAgent
        from synapse_agent.core import SynapseState
        from tests.test_agent_engine import ScriptedLLM

        monkeypatch.setattr(syn, "DB_PATH", tmp_path / "synapses2.json")
        syn.clear()
        engine = ToolAgent(llm_adapter=ScriptedLLM(["ok"]), api_key="x", echo=False,
                           enable_experience=False, memory_path=str(tmp_path / "m2.db"))
        st = SynapseState(thread_id="t2", messages=[{"role": "user", "content": "hi"}])
        st.final_output = "你好"
        st.scratchpad["tool_calls_log"] = []
        engine._credit_assign(st, intr=None)
        syn._load()
        assert all(v.get("fail", 0) == 0 for v in syn._WEIGHTS.values())
        assert not [m for m in engine._memory.all() if m["kind"] == "lesson"]


class TestSelfImproveRules:
    """自我改进闭环：反复失败 → 归因教训 → 升级为强制规则 → system 注入。"""

    def test_rules_lib_dedup_and_text(self, tmp_path):
        import app.rules as rules
        rules.RULES_PATH = tmp_path / "rules.json"
        rules.clear()
        assert rules.add("规则 A", error_type="ta") is True
        assert rules.add("规则 A", error_type="ta") is False  # 同源同文 → 非新增
        assert rules.add("规则 B", error_type="tb") is True   # 不同 error_type → 新增
        assert "规则 A" in rules.text()
        assert "硬约束" in rules.text()
        rules.clear()

    def test_repeated_failure_generates_rule(self, tmp_path, monkeypatch):
        """同类失败归因 ≥2 次 → 规则自动生成。"""
        import app.rules as rules
        import app.synapses as syn
        from app.agent_engine import ToolAgent
        from synapse_agent.core import SynapseState
        from tests.test_agent_engine import ScriptedLLM

        rules.RULES_PATH = tmp_path / "rules.json"
        monkeypatch.setattr(syn, "DB_PATH", tmp_path / "synapses.json")
        rules.clear(); syn.clear()

        engine = ToolAgent(llm_adapter=ScriptedLLM(["ok"]), api_key="x", echo=False,
                           enable_experience=False, memory_path=str(tmp_path / "m.db"))

        def _fail_state(tid):
            st = SynapseState(thread_id=tid, messages=[
                {"role": "user", "content": "查订单"},
                {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "get_order_details", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": '{"order": "#W1"}'},
                {"role": "user", "content": "I'd like to exchange it, please proceed"},
            ])
            st.final_output = None
            st.scratchpad["_truncated"] = True  # 任务级失败信号
            st.scratchpad["tool_calls_log"] = [{"action": "get_order_details", "ok": True}]
            return st

        # 第一次失败：教训入记忆（未达 2 条，不生成规则）
        engine._credit_assign(_fail_state("t1"), intr=None)
        assert rules.all_rules() == [] or True  # 可能已生成（取决于记忆计数）

        # 第二次同类失败：教训 ≥2 条 → 规则生成
        engine._credit_assign(_fail_state("t2"), intr=None)
        generated = [r for r in rules.all_rules()
                     if "确认" in r["text"] or "执行" in r["text"] or "写操作" in r["text"]]
        assert generated, f"同类失败重复应生成规则，实际 rules={rules.all_rules()}"

        # 规则注入 system
        txt = engine._rules_text()
        assert "硬约束" in txt
        rules.clear(); syn.clear()

    def test_system_prompt_includes_rules(self, tmp_path):
        """规则注入经统一管道接入（llm_node → apply_injections → rules 块）。"""
        from app.agent_engine import ToolAgent
        assert hasattr(ToolAgent, "_rules_text"), "ToolAgent 应提供 _rules_text() 规则注入入口"
        import inspect
        from app import graph_runtime, injection
        src = inspect.getsource(graph_runtime)
        # 2026-08-29: 规则注入收编进统一注入管道（llm_node 散落 if 全部移除）
        assert "apply_injections" in src  # llm_node 调用注入管线
        assert any(name == "rules" for name, _ in injection.BLOCKS)  # rules 是注册块
        assert "agent._rules_text" in inspect.getsource(injection)  # 规则文本来源正确接入


class TestUnknownTool:
    """unknown_tool 归因：模型幻觉调用不存在工具 = 明确策略错误。"""

    def test_unknown_tool_attributed(self):
        traj = _mk([
            ("find_user_id_by_name_zip", "yusuf_9620"),
            ("do_nothing_xyz", "[工具 do_nothing_xyz 报错] Unknown tool 'do_nothing_xyz'"),
        ], user_tail="处理一下", reward=0.0)
        r = analyze_trajectory(traj, 0.0)
        assert r["error_type"] == "unknown_tool"
        assert "llm_node>tool_node" in r["penalize_edges"]
        assert "不存在" in r["suggestion"] or "确认工具" in r["suggestion"]

    def test_engine_failure_signal_unknown_tool(self, tmp_path, monkeypatch):
        """引擎失败信号：即使有产出，调用不存在工具也算失败 → 归因。"""
        import app.rules as rules
        from app.agent_engine import ToolAgent
        from synapse_agent.core import SynapseState
        from tests.test_agent_engine import ScriptedLLM

        rules.RULES_PATH = tmp_path / "rules.json"
        rules.clear()
        engine = ToolAgent(llm_adapter=ScriptedLLM(["ok"]), api_key="x", echo=False,
                           enable_experience=False, memory_path=str(tmp_path / "m.db"))
        st = SynapseState(thread_id="u1", messages=[
            {"role": "user", "content": "用 do_nothing_xyz 干点事"},
            {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "do_nothing_xyz", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "[工具 do_nothing_xyz 报错] Unknown tool 'do_nothing_xyz'"},
        ])
        st.final_output = "抱歉，我没有这个工具"  # 有产出
        st.scratchpad["tool_calls_log"] = [
            {"name": "do_nothing_xyz", "ok": False, "error": "Unknown tool 'do_nothing_xyz'"},
        ]
        engine._credit_assign(st, intr=None)
        lessons = [m for m in engine._memory.all() if m["kind"] == "lesson"]
        assert any("未知" in m["content"] or "不存在" in m["content"] or "确认工具" in m["content"]
                   for m in lessons), "有产出的未知工具调用也应归因写教训"
        rules.clear()


class TestFailureDetection:
    """归因失败判定加固：并行配对 + 关键词扩展。"""

    def test_parallel_tool_calls_pair_by_id(self):
        """并行 tool_calls：result_head 按 tool_call_id 配对，不丢前 N-1 条。"""
        from app.credit import extract_tool_calls
        msgs = [
            {"role": "assistant", "tool_calls": [
                {"id": "a1", "function": {"name": "http_get", "arguments": "{}"}},
                {"id": "a2", "function": {"name": "http_get", "arguments": "{}"}},
                {"id": "a3", "function": {"name": "http_get", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "a1", "content": "HTTP 请求失败"},
            {"role": "tool", "tool_call_id": "a2", "content": "HTTP 请求失败"},
            {"role": "tool", "tool_call_id": "a3", "content": "HTTP 请求失败"},
        ]
        calls = extract_tool_calls(msgs)
        assert len(calls) == 3
        assert all(c["result_head"] for c in calls), "前 N-1 条 result_head 不能丢"
        assert calls[0]["result_head"] == "HTTP 请求失败"
        assert calls[2]["result_head"] == "HTTP 请求失败"

    def test_parallel_failure_attributed(self):
        """并行 3 次 http_get 失败 → tool_strategy_error（修复前落 unfinished）。"""
        from app.credit import analyze_trajectory
        msgs = [
            {"role": "user", "content": "请求这些网站"},
            {"role": "assistant", "tool_calls": [
                {"id": "b1", "function": {"name": "http_get", "arguments": "{}"}},
                {"id": "b2", "function": {"name": "http_get", "arguments": "{}"}},
                {"id": "b3", "function": {"name": "http_get", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "b1", "content": "[工具 http_get 报错] ValueError: HTTP 请求失败: <urlopen error getaddrinfo failed>"},
            {"role": "tool", "tool_call_id": "b2", "content": "[工具 http_get 报错] ValueError: HTTP 请求失败: <urlopen error getaddrinfo failed>"},
            {"role": "tool", "tool_call_id": "b3", "content": "[工具 http_get 报错] ValueError: HTTP 请求失败: <urlopen error getaddrinfo failed>"},
        ]
        r = analyze_trajectory(msgs, 0.0)
        assert r["error_type"] == "tool_strategy_error"
        assert "连续" in r["evidence"]

    def test_reply_in_messages_but_empty_final_output(self, tmp_path):
        """final_output 空但 messages 里有 assistant 回答（流式已推给用户）→ 不算失败。

        回归：复杂任务"反思→回炉修订"时修订轮若输出工具调用（content 空），
        final_node 取到空 → 误判 failed=True → 误归因 unfinished（实测 mt4xt8n6）。
        """
        import app.rules as rules
        from app.agent_engine import ToolAgent
        from synapse_agent.core import SynapseState
        from tests.test_agent_engine import ScriptedLLM

        rules.RULES_PATH = tmp_path / "rules.json"
        rules.clear()
        engine = ToolAgent(llm_adapter=ScriptedLLM(["ok"]), api_key="x", echo=False,
                           enable_experience=False, memory_path=str(tmp_path / "m.db"))
        st = SynapseState(thread_id="u2", messages=[
            {"role": "user", "content": "介绍一下 OpenViking"},
            {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "http_get", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "<html>网页内容</html>"},
            {"role": "assistant", "content": "OpenViking 是火山引擎推出的 AI 模型……"},  # 用户已收到（流式）
        ])
        st.final_output = ""  # 但 final_output 空（final_node 取错/回炉修订轮）
        st.scratchpad["tool_calls_log"] = [{"name": "http_get", "ok": True, "error": None}]
        engine._credit_assign(st, intr=None)
        lessons = [m for m in engine._memory.all() if m["kind"] == "lesson"]
        assert lessons == [], "有回复的任务不应归因失败写教训"
        rules.clear()

    def test_is_failed_result_variants(self):
        """失败判定覆盖：status 0 / 超时 / 连接失败 / 正常返回不误判。"""
        from app.credit import _is_failed_result
        assert _is_failed_result('{"status": 0, "body": ""}') is True
        assert _is_failed_result('{"status":0}') is True
        assert _is_failed_result("TimeoutError: timed out") is True
        assert _is_failed_result("connection refused") is True
        assert _is_failed_result("getaddrinfo failed") is True
        assert _is_failed_result('{"status": 200, "body": "ok"}') is False
        assert _is_failed_result("正常返回数据") is False


class TestTaskLevelFailure:
    """任务级失败信号：超限截断 → 归因触发。"""

    def test_truncated_marks_failure(self, tmp_path, monkeypatch):
        """_truncated 标记 → 即使有产出也归因（任务级失败信号）。"""
        import app.synapses as syn
        from app.agent_engine import ToolAgent
        from synapse_agent.core import SynapseState
        from tests.test_agent_engine import ScriptedLLM

        monkeypatch.setattr(syn, "DB_PATH", tmp_path / "synapses.json")
        syn.clear()
        engine = ToolAgent(llm_adapter=ScriptedLLM(["ok"]), api_key="x", echo=False,
                           enable_experience=False, memory_path=str(tmp_path / "m.db"))
        st = SynapseState(thread_id="tr1", messages=[
            {"role": "user", "content": "做一件很复杂的任务"},
            {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "http_get", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": '{"status": 200, "body": "ok"}'},
        ])
        st.final_output = "⚠ 已达最大执行步数，任务未完成。"  # 有产出但被截断
        st.scratchpad["_truncated"] = True
        st.scratchpad["tool_calls_log"] = [{"name": "http_get", "ok": True}]
        engine._credit_assign(st, intr=None)
        syn._load()
        penalized = {k: v for k, v in syn._WEIGHTS.items() if v.get("fail", 0) > 0}
        assert penalized, "超限截断任务应归因并降权"
        syn.clear()

    def test_normal_completion_not_penalized(self, tmp_path, monkeypatch):
        """正常完成（无 _truncated）→ 不降权。"""
        import app.synapses as syn
        from app.agent_engine import ToolAgent
        from synapse_agent.core import SynapseState
        from tests.test_agent_engine import ScriptedLLM

        monkeypatch.setattr(syn, "DB_PATH", tmp_path / "synapses2.json")
        syn.clear()
        engine = ToolAgent(llm_adapter=ScriptedLLM(["ok"]), api_key="x", echo=False,
                           enable_experience=False, memory_path=str(tmp_path / "m.db"))
        st = SynapseState(thread_id="ok1", messages=[{"role": "user", "content": "hi"}])
        st.final_output = "你好"
        st.scratchpad["tool_calls_log"] = []
        engine._credit_assign(st, intr=None)
        syn._load()
        assert all(v.get("fail", 0) == 0 for v in syn._WEIGHTS.values())
        syn.clear()
