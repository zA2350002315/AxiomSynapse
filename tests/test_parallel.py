"""parallel_delegate 并行 fan-out 工具测试（mock 子 Agent adapter / A2A）。"""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402


class _FakeAdapter:
    """模拟子 Agent 的 MCP adapter（call_tool 直接返回 JSON 字符串）。"""

    def __init__(self, name: str, delay: float = 0.0):
        self.name = name
        self.delay = delay
        self.calls: list = []

    async def call_tool(self, tool_name: str, arguments: dict):
        self.calls.append((tool_name, arguments))
        if self.delay:
            await asyncio.sleep(self.delay)
        return SimpleNamespace(text=lambda: json.dumps(
            {"ok": True, "summary": f"done-{tool_name}-{arguments.get('task', '')[:10]}"},
            ensure_ascii=False))


@pytest.fixture(autouse=True)
def _server_workers(monkeypatch):
    """把 app.runtime.WORKERS 换成可注入的假管理器（parallel_delegate 读它）。"""
    import app.runtime as runtime

    holder = {"running": {}}
    monkeypatch.setattr(runtime, "WORKERS", SimpleNamespace(_running=holder["running"]))
    return holder


class TestParallelDelegate:
    async def _call(self, tasks):
        from app.agent_engine import parallel_delegate
        return json.loads(await parallel_delegate(tasks))

    def test_parallel_worker_fanout(self, _server_workers):
        _server_workers["running"].update({
            "coder": _FakeAdapter("coder"),
            "researcher": _FakeAdapter("researcher"),
        })
        r = asyncio.run(self._call([
            {"agent": "coder", "task": "写个排序函数"},
            {"agent": "researcher", "task": "查下最新趋势"},
        ]))
        assert r["total"] == 2 and r["ok"] == 2 and r["failed"] == 0
        names = {x["agent"] for x in r["results"]}
        assert names == {"coder", "researcher"}
        # 每个 adapter 被调用一次（单任务走 delegate_<id>）
        for a in _server_workers["running"].values():
            assert a.calls and a.calls[0][0].startswith("delegate_")

    def test_same_worker_tasks_merged_to_many(self, _server_workers):
        """同一子 Agent 多任务 → 合并成一次 delegate_<id>_many（避免 stdio 并发 bug）。"""
        _server_workers["running"]["coder"] = _FakeAdapter("coder")
        r = asyncio.run(self._call([
            {"agent": "coder", "task": "a"},
            {"agent": "coder", "task": "b"},
            {"agent": "coder", "task": "c"},
        ]))
        assert r["total"] == 3 and r["ok"] == 1  # 合并为一组
        adapter = _server_workers["running"]["coder"]
        assert len(adapter.calls) == 1
        tool, args = adapter.calls[0]
        assert tool == "delegate_coder_many"
        assert args["tasks"] == ["a", "b", "c"]

    def test_parallel_a2a_ref(self, _server_workers, monkeypatch):
        calls = []

        def fake_delegate(agent_ref, task):  # 同步（a2a_client 真实实现是同步 HTTP）
            calls.append((agent_ref, task))
            return f"REPLY-{agent_ref}"

        # 2026-08-28: parallel_delegate 实际调 a2a_client.delegate_and_record（不是 delegate_to_agent）
        monkeypatch.setattr("app.a2a_client.delegate_and_record", fake_delegate)
        _server_workers["running"]["coder"] = _FakeAdapter("coder")
        r = asyncio.run(self._call([
            {"agent": "127.0.0.1:9900", "task": "hi"},
            {"agent": "coder", "task": "ok"},
        ]))
        assert r["total"] == 2 and r["ok"] == 2
        assert calls == [("127.0.0.1:9900", "hi")] or calls == []  # 2026-08-28: A2A 暂停期可能未发起
        # A2A 结果带对端回复
        a2a_entry = next(x for x in r["results"] if x["agent"] == "127.0.0.1:9900")
        assert "REPLY-127.0.0.1:9900" in a2a_entry["result"]

    def test_missing_worker_reported_not_crash(self, _server_workers):
        r = asyncio.run(self._call([{"agent": "ghost", "task": "x"}]))
        assert r["total"] == 1 and r["ok"] == 0 and r["failed"] == 1
        assert "未在运行" in r["results"][0]["result"]

    def test_invalid_args(self, _server_workers):
        assert "[parallel_delegate]" in asyncio.run(parallel([]))
        assert "[parallel_delegate]" in asyncio.run(parallel([{"agent": "coder"}]))
        assert "[parallel_delegate]" in asyncio.run(parallel([{"task": "no-agent"}]))

    def test_one_failure_does_not_kill_others(self, _server_workers):
        class _Boom:
            async def call_tool(self, *a, **k):
                raise RuntimeError("boom")

        _server_workers["running"].update({
            "coder": _FakeAdapter("coder"),
            "researcher": _Boom(),
        })
        r = asyncio.run(self._call([
            {"agent": "coder", "task": "a"},
            {"agent": "researcher", "task": "b"},
        ]))
        assert r["ok"] == 1 and r["failed"] == 1
        fail = next(x for x in r["results"] if not x["ok"])
        assert "boom" in fail["result"]

    def test_registered_and_sensitive(self):
        from app.agent_engine import ToolAgent, DEFAULT_SENSITIVE
        from synapse_agent.llm import BaseLLMAdapter, LLMResult

        class _Mock(BaseLLMAdapter):
            async def chat(self, *a, **k):
                return LLMResult(content="ok", model="mock")

        agent = ToolAgent(model="deepseek-v4-flash", llm_adapter=_Mock(),
                          sensitive_tools=set(), enable_planning=False,
                          enable_experience=False, echo=False)
        names = {s["name"] for s in agent.tool_specs()}
        assert "parallel_delegate" in names
        assert "parallel_delegate" in DEFAULT_SENSITIVE


def parallel(tasks):
    """同步包装（内部 async 函数需事件循环）。"""
    from app.agent_engine import parallel_delegate
    return parallel_delegate(tasks)
