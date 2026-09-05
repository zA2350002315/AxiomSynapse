"""GraphTracer 可观测性测试：色彩日志开关 / JSON Trace 事件流 / JSONL 落盘 / 错误标记 / 并发隔离。"""
import asyncio
import io
import json

import pytest

from synapse_agent import (
    BaseSpanExporter,
    GraphTracer,
    SynapseGraph,
    SynapseState,
)


def run(coro):
    return asyncio.run(coro)


def build_app():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("llm_node")
    async def llm_node(state):
        state.scratchpad["x"] = 1
        return state

    @app.node("final_node")
    async def final_node(state):
        state.final_output = state.scratchpad["x"]
        return state

    app.set_entry_point("llm_node").add_edge("llm_node", "final_node")
    return app


def test_tracer_emits_complete_event_stream():
    app = build_app()
    tracer = GraphTracer(echo=False).attach(app)

    state = run(app.run(SynapseState(thread_id="t-1")))
    events = tracer.events()

    # 事件流结构：run_start → node_start/node_end 成对 → run_end
    assert events[0]["event"] == "run_start"
    assert events[0]["thread_id"] == "t-1"
    assert events[-1]["event"] == "run_end"
    assert events[-1]["status"] == "ok"
    assert events[-1]["total_steps"] == 2

    starts = [e for e in events if e["event"] == "node_start"]
    ends = [e for e in events if e["event"] == "node_end"]
    assert [e["node"] for e in starts] == ["llm_node", "final_node"]
    assert len(starts) == len(ends) == 2
    # 节点事件在 run 内部、按执行顺序成对出现
    kinds = [e["event"] for e in events]
    assert kinds.index("node_start") < kinds.index("node_end")
    # 耗时为正数
    assert all(e["duration_ms"] is not None and e["duration_ms"] >= 0 for e in ends)
    # 状态为 ok（无错误）
    assert all(e["status"] == "ok" for e in ends)
    assert state.final_output == 1


def test_tracer_color_off_produces_no_ansi():
    buf = io.StringIO()
    app = build_app()
    tracer = GraphTracer(echo=True, color=False, out=buf).attach(app)
    run(app.run(SynapseState(thread_id="t-ansi")))

    text = buf.getvalue()
    assert "\033[" not in text
    assert "run_start" in text and "llm_node" in text and "run_end" in text


def test_tracer_color_on_has_ansi():
    buf = io.StringIO()
    app = build_app()
    tracer = GraphTracer(echo=True, color=True, out=buf).attach(app)
    run(app.run(SynapseState(thread_id="t-ansi2")))
    assert "\033[" in buf.getvalue()


def test_tracer_writes_jsonl_file(tmp_path):
    trace_path = tmp_path / "trace.jsonl"
    app = build_app()
    tracer = GraphTracer(echo=False, trace_file=trace_path).attach(app)
    run(app.run(SynapseState(thread_id="t-file")))

    lines = trace_path.read_text(encoding="utf-8").strip().splitlines()
    records = [json.loads(line) for line in lines]
    assert len(records) == len(tracer.events())
    assert records[0]["event"] == "run_start"
    assert records[-1]["event"] == "run_end"
    # 每行都可独立解析为合法 JSON
    for rec in records:
        assert "event" in rec and "ts" in rec


def test_tracer_marks_error_status():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("flaky")
    async def flaky(state):
        raise RuntimeError("boom")  # 无 retry → 写入 state.error

    app.set_entry_point("flaky")
    tracer = GraphTracer(echo=False).attach(app)
    state = run(app.run(SynapseState(thread_id="t-err")))

    assert state.error is not None
    end = [e for e in tracer.events() if e["event"] == "node_end"][0]
    assert end["status"] == "error"
    assert end["node"] == "flaky"


def test_tracer_concurrent_runs_isolated_by_thread():
    app = build_app()
    tracer = GraphTracer(echo=False).attach(app)

    async def main():
        return await asyncio.gather(
            app.run(SynapseState(thread_id="A")),
            app.run(SynapseState(thread_id="B")),
            app.run(SynapseState(thread_id="C")),
        )

    run(main())
    events = tracer.events()

    # 每个 thread 都有完整的 run_start → ... → run_end 序列
    for tid in ("A", "B", "C"):
        seq = [e for e in events if e["thread_id"] == tid]
        assert seq[0]["event"] == "run_start"
        assert seq[-1]["event"] == "run_end"
        assert seq[-1]["total_steps"] == 2
    # 3 条 run_end、6 对节点事件，无串扰
    assert len([e for e in events if e["event"] == "run_end"]) == 3
    assert len([e for e in events if e["event"] == "node_end"]) == 6


def test_tracer_to_json_is_parseable():
    app = build_app()
    tracer = GraphTracer(echo=False).attach(app)
    run(app.run(SynapseState(thread_id="t-json")))
    parsed = json.loads(tracer.to_json())
    assert isinstance(parsed, list) and parsed
    assert parsed[0]["event"] == "run_start"


# ============================================================================
# 升级：实时 Token 统计 + 工具参数快照 + Span 导出（OTLP）
# ============================================================================


def build_observed_app():
    """llm_node 写 last_usage（token），tool_node 写 last_tool_call（快照）。"""
    from synapse_agent import ToolRegistry

    app = SynapseGraph(state_schema=SynapseState)
    registry = ToolRegistry()

    @registry.tool
    def get_weather(city: str) -> dict:
        """天气。Args:\n        city: 城市。"""
        return {"city": city, "temp_c": 26}

    @app.node("llm_node")
    async def llm_node(state):
        # 业务节点把 LLM usage 写入约定键，tracer 消费并累计
        state.scratchpad["last_usage"] = {"prompt_tokens": 87, "completion_tokens": 32, "total_tokens": 119}
        state.scratchpad["tool_call"] = {"action": "get_weather", "args": {"city": "深圳"}}
        return state

    @app.node("tool_node")
    async def tool_node(state):
        call = state.scratchpad.pop("tool_call")
        res = await registry.acall(call["action"], **call["args"])
        # 业务节点把工具调用快照写入约定键
        state.scratchpad["last_tool_call"] = {
            "name": res.name, "args": call["args"], "ok": res.ok,
            "result": res.result if res.ok else None,
            "error": res.error if not res.ok else None,
        }
        state.final_output = res.result
        return state

    app.set_entry_point("llm_node").add_edge("llm_node", "tool_node")
    return app


def test_tracer_tokens_and_tool_snapshot():
    app = build_observed_app()
    tracer = GraphTracer(echo=False).attach(app)
    state = run(app.run(SynapseState(thread_id="t-obs")))

    ends = [e for e in tracer.events() if e["event"] == "node_end"]
    llm_end = [e for e in ends if e["node"] == "llm_node"][0]
    tool_end = [e for e in ends if e["node"] == "tool_node"][0]

    # 实时 Token 统计：usage 出现在 node_end 事件
    assert llm_end["usage"] == {"prompt_tokens": 87, "completion_tokens": 32, "total_tokens": 119}
    # 工具参数快照：name/args/ok/result 完整
    assert tool_end["tool"]["name"] == "get_weather"
    assert tool_end["tool"]["args"] == {"city": "深圳"}
    assert tool_end["tool"]["ok"] is True
    assert tool_end["tool"]["result"] == {"city": "深圳", "temp_c": 26}

    # run_end 汇总累计 token；token_totals() 可直接查询
    run_end = [e for e in tracer.events() if e["event"] == "run_end"][0]
    assert run_end["tokens"] == {"prompt_tokens": 87, "completion_tokens": 32, "total_tokens": 119,
                                  "cache_hit_tokens": 0, "cache_miss_tokens": 0}
    assert tracer.token_totals("t-obs")["total_tokens"] == 119
    assert state.final_output == {"city": "深圳", "temp_c": 26}


class CollectingExporter(BaseSpanExporter):
    def __init__(self):
        self.spans = []

    def export(self, span):
        self.spans.append(span)


def test_tracer_exporter_receives_merged_spans():
    exporter = CollectingExporter()
    app = build_observed_app()
    tracer = GraphTracer(echo=False, exporter=exporter).attach(app)
    run(app.run(SynapseState(thread_id="t-span")))

    assert len(exporter.spans) == 2
    llm_span = next(s for s in exporter.spans if s["name"] == "llm_node")
    tool_span = next(s for s in exporter.spans if s["name"] == "tool_node")

    # Span 结构：trace_id 同源、id/时间戳齐全
    assert llm_span["trace_id"] == tool_span["trace_id"]
    assert len(llm_span["span_id"]) == 16
    assert llm_span["start_time_unix_nano"] < llm_span["end_time_unix_nano"]
    # 属性：latency / token / 工具快照
    assert "latency_ms" in llm_span["attributes"]
    assert llm_span["attributes"]["usage.prompt_tokens"] == 87
    assert tool_span["attributes"]["tool.name"] == "get_weather"
    assert "深圳" in tool_span["attributes"]["tool.args"]
    assert tool_span["attributes"]["tool.ok"] is True


def test_otlp_http_exporter_builds_valid_payload(monkeypatch):
    from synapse_agent import OtlpHttpExporter

    captured = {}

    class FakeResp:
        def read(self):
            return b"{}"

    def fake_urlopen(req, timeout=5.0):
        captured["url"] = req.full_url
        captured["content_type"] = req.get_header("Content-type")
        captured["payload"] = json.loads(req.data.decode())
        return FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    exporter = OtlpHttpExporter(endpoint="http://127.0.0.1:4318/v1/traces", service_name="svc-test")
    exporter.export({
        "name": "llm_node", "trace_id": "ab" * 16, "span_id": "cd" * 8,
        "start_time_unix_nano": 1000, "end_time_unix_nano": 2000,
        "attributes": {"thread_id": "t-1", "status": "ok", "latency_ms": 1.2},
    })

    assert captured["url"].endswith("/v1/traces")
    assert captured["content_type"] == "application/json"
    body = captured["payload"]
    assert body["resourceSpans"][0]["resource"]["attributes"][0] == {
        "key": "service.name", "value": {"stringValue": "svc-test"}
    }
    span = body["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert span["traceId"] == "ab" * 16
    assert span["spanId"] == "cd" * 8
    assert span["startTimeUnixNano"] == "1000"
    assert span["name"] == "llm_node"
    assert span["status"]["code"] == 1  # ok



def test_attach_rejects_when_run_already_wrapped():
    """同一张图禁止第二个 tracer 再包 run（P5 审查加固）。

    修复前：tracer B 在 tracer A 未 detach 时 attach 同一张图，会把 A 的包装叠在
    自己下面；随后 A.detach 按 ``__wrapped__`` 解包会把 B 的包装也一起摘掉
    （或顺序颠倒时 B 摘到 A 的层）——多 tracer 同图是未定义行为，直接拒绝。
    """
    from synapse_agent import SynapseError

    app = build_app()
    tracer_a = GraphTracer(echo=False).attach(app)
    try:
        with pytest.raises(SynapseError):
            GraphTracer(echo=False).attach(app)
    finally:
        tracer_a.detach()
    # detach 后可再挂新 tracer（换图/重建场景不受影响）
    tracer_b = GraphTracer(echo=False).attach(app)
    state = run(app.run(SynapseState(thread_id="t-reattach")))
    assert state.final_output is not None
    tracer_b.detach()


def test_detach_only_unwraps_own_layer():
    """detach 只解自己包的那层；他人再包装时不得盲目 ``__wrapped__``（纵深防御）。

    attach 拒绝叠加后此路径理论上不可达，此处锁定 detach 实现细节：仅当顶层
    run 确系本 tracer 的包装时才解包，否则保持现状。
    """
    app = build_app()
    tracer = GraphTracer(echo=False).attach(app)
    assert tracer._wrapped_run is app.run  # 顶层是本 tracer 的包装
    tracer.detach()
    # detach 后 run 已还原为原始方法（无 __wrapped__ 链）
    assert getattr(app.run, "__wrapped__", None) is None
    # 已 detach 的 tracer 再 detach 是幂等空操作
    tracer.detach()
    assert tracer._app is None
