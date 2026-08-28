"""trace 脱敏测试：工具参数敏感字段打码，scratchpad 原始保留。

离线、零 LLM。
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from synapse_agent.tracer import mask_secrets  # noqa: E402
from tests.test_memory import make_agent  # noqa: E402


class TestMaskSecrets:
    def test_sensitive_keys_masked(self):
        m = mask_secrets({
            "headers": {"Authorization": "Bearer sk-abcdefgh123456789"},
            "apiKey": "k-123456789012345",
            "token": "t-abcdefghijklmnop",
            "password": "p@ssw0rd",
            "name": "正常字段",
            "n": 42,
        })
        assert "sk-abcdefgh" not in str(m["headers"]["Authorization"])
        assert "***" in str(m["headers"]["Authorization"])
        assert "123456789012345" not in str(m["apiKey"])
        assert "p@ssw0rd" not in str(m["password"])
        assert m["name"] == "正常字段"  # 非敏感键原样
        assert m["n"] == 42

    def test_nested_and_inline_masked(self):
        m = mask_secrets({
            "args": [{"client_secret": "ss-abcdefghijkl"}],
            "raw": "x=1, Bearer xyzabcdefghijkl done",
        })
        assert "ss-abcdefghijkl" not in str(m)
        assert "Bearer" in m["raw"] and "xyzabcdefghijkl" not in m["raw"]

    def test_plain_data_untouched(self):
        m = mask_secrets({"query": "如何写报告", "files": ["a.txt"], "ok": True})
        assert m == {"query": "如何写报告", "files": ["a.txt"], "ok": True}


class TestTraceMasking:
    def test_tool_args_masked_in_trace(self, tmp_path):
        """工具带 API key 调用 → trace 事件中参数已脱敏。"""
        agent = make_agent(tmp_path, [
            {"id": "c1", "function": {
                "name": "http_post",
                "arguments": '{"url":"https://api.x.com/v1","headers":{"Authorization":"Bearer sk-test-abcdefghijklmnop"},"body":"{}"}'}},
            "请求完成",
        ])
        asyncio.run(agent.run("tm1", "调用一下"))
        # 从 trace 事件流里找 http_post 的工具快照
        events = agent.tracer._events
        tool_recs = [e for e in events if e.get("event") == "node_end" and e.get("tool")]
        assert tool_recs
        args = json.dumps(tool_recs[0]["tool"].get("args", {}), ensure_ascii=False)
        assert "sk-test-abcdefghijklmnop" not in args  # 已脱敏
        assert "***" in args

    def test_otlp_attrs_masked(self, tmp_path):
        """OTLP 导出 attributes 的 tool.args 已脱敏（遍历全部 span，取工具节点那条）。"""
        seen = {"attrs_list": []}

        class CaptureExporter:
            def export(self, span):
                seen["attrs_list"].append(span["attributes"])

        agent = make_agent(tmp_path, [
            {"id": "c2", "function": {
                "name": "http_get",
                "arguments": '{"url":"https://a.com","headers":{"X-Api-Key":"k-abcdefghijklmnop"}}'}},
            "done",
        ])
        agent.tracer._exporter = CaptureExporter()
        asyncio.run(agent.run("tm2", "请求"))
        all_attrs = json.dumps(seen["attrs_list"], ensure_ascii=False)
        assert "k-abcdefghijklmnop" not in all_attrs  # 任何 span 都无原始 key
        tool_attrs = [a for a in seen["attrs_list"] if "tool.name" in a]
        assert tool_attrs  # 工具节点 span 存在
        assert "***" in json.dumps(tool_attrs[0], ensure_ascii=False)  # 已脱敏
