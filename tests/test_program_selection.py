import asyncio
import json
from types import SimpleNamespace

from app.program.selection import program_prompt_entry, select_program_candidates
from app.program.runner import ProgramRegistry
from app.agent_engine.program_mixin import ProgramMixin


def program(pid, capability, **changes):
    item = {
        "id": pid,
        "version": 1,
        "routed": True,
        "capability": capability,
        "preconditions": ["数据源可用"],
        "outputs": ["质量日报"],
        "side_effects": [],
        "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}},
        "feedback": {"business": {"sample_sufficient": False, "success_rate": None}},
        "performance": {"sample_sufficient": False, "avg_latency_ms": None},
    }
    item.update(changes)
    return item


def test_only_related_routed_programs_are_selected_and_exact_duplicates_collapsed():
    candidates = [
        program("report-v1", "生成质量日报"),
        program("report-v2", "质量日报生成"),
        program("weather", "查询城市天气", outputs=["城市天气"]),
        program("disabled", "生成质量日报", routed=False),
    ]

    selected = select_program_candidates("生成质量日报", candidates)

    assert [item["id"] for item in selected] == ["report-v1"]


def test_duplicate_choice_prefers_business_quality_before_latency():
    slower_but_better = program("better", "生成质量日报", feedback={
        "business": {"sample_sufficient": True, "success_rate": 0.95}},
        performance={"sample_sufficient": True, "avg_latency_ms": 2000})
    faster_but_worse = program("faster", "生成质量日报", feedback={
        "business": {"sample_sufficient": True, "success_rate": 0.8}},
        performance={"sample_sufficient": True, "avg_latency_ms": 300})

    selected = select_program_candidates("生成质量日报", [faster_but_worse, slower_but_better])

    assert [item["id"] for item in selected] == ["better"]


def test_duplicate_choice_uses_latency_when_business_samples_are_insufficient():
    slower = program("slower", "生成质量日报", performance={
        "sample_sufficient": True, "avg_latency_ms": 2000})
    faster = program("faster", "生成质量日报", performance={
        "sample_sufficient": True, "avg_latency_ms": 300})

    selected = select_program_candidates("生成质量日报", [slower, faster])

    assert [item["id"] for item in selected] == ["faster"]


def test_candidate_list_is_capped_after_relevance_and_deduplication():
    candidates = [
        program(f"report-{index}", f"生成质量日报 {index}", outputs=[f"日报 {index}"])
        for index in range(12)
    ]

    selected = select_program_candidates("生成质量日报", candidates)

    assert len(selected) == 8
    assert [item["id"] for item in selected] == [f"report-{index}" for index in range(8)]


def test_prompt_budget_skips_an_oversized_candidate_and_keeps_smaller_matches():
    oversized = program("large", "生成质量日报", task_description="日报说明" * 3000,
                        outputs=["超长说明日报"])
    compact = program("small", "生成质量日报", task_description="生成日报")

    selected = select_program_candidates("生成质量日报", [oversized, compact])

    assert [item["id"] for item in selected] == ["small"]


def test_total_program_directory_stays_within_prompt_byte_budget():
    candidates = [
        program(f"report-{index}", f"生成质量日报 {index}",
                task_description="业务说明" * 700, outputs=[f"日报 {index}"])
        for index in range(8)
    ]

    selected = select_program_candidates("生成质量日报", candidates)
    directory = [program_prompt_entry(item) for item in selected]

    assert len(directory) < 8
    assert len(json.dumps(directory, ensure_ascii=False).encode("utf-8")) <= 8192


def test_no_relevant_candidate_returns_empty_for_normal_agent_fallback():
    assert select_program_candidates("今天天气怎样", [program("report", "生成质量日报")]) == []


def test_parameterized_city_program_matches_a_new_location_request():
    candidate = program("city-query", "查询杭州的信息")

    selected = select_program_candidates("换个地方，看看北京", [candidate])

    assert [item["id"] for item in selected] == ["city-query"]


def test_historical_task_description_is_retrievable_as_program_memory():
    candidate = program(
        "sales-weekly-report", "数据整理流程", task_description="每周整理销售流水生成销售周报",
        preconditions=[], outputs=["报告文件"], input_schema={}, match_keywords=[],
    )

    selected = select_program_candidates("每周整理销售流水生成销售周报", [candidate])

    assert [item["id"] for item in selected] == ["sales-weekly-report"]


def test_program_run_records_wall_time_and_status(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_ARTIFACT_DB", str(tmp_path / "programs.db"))

    class Agent:
        _programs = {"report": SimpleNamespace(version=2)}

        async def _exec_program_inner(self, *args, **kwargs):
            return {"reply": "ok", "program": {"version": 2, "status": "verified"}}

    result = asyncio.run(ProgramMixin._exec_program(Agent(), "report", "thread", "日报"))

    performance = ProgramRegistry().performance_many([("report", 2)])[("report", 2)]
    assert result["reply"] == "ok"
    assert performance["runs"] == 1
    assert performance["verified_runs"] == 1
    assert performance["avg_latency_ms"] is not None
    assert not performance["sample_sufficient"]


def test_performance_uses_verified_runs_and_requires_five_samples(tmp_path):
    registry = ProgramRegistry(str(tmp_path / "programs.db"))
    for duration in (100, 200, 300, 400):
        registry.record_run("report", 1, status="verified", duration_ms=duration)
    registry.record_run("report", 1, status="failed", duration_ms=50)
    registry.record_run("report", 1, status="pending", duration_ms=20)

    performance = registry.performance_many([("report", 1)])[("report", 1)]

    assert performance == {
        "runs": 6,
        "verified_runs": 4,
        "avg_latency_ms": 250.0,
        "sample_sufficient": False,
    }


def test_performance_uses_only_the_latest_hundred_runs(tmp_path):
    registry = ProgramRegistry(str(tmp_path / "programs.db"))
    for duration in range(1, 106):
        registry.record_run("report", 1, status="verified", duration_ms=duration)

    performance = registry.performance_many([("report", 1)])[("report", 1)]

    assert performance == {
        "runs": 100,
        "verified_runs": 100,
        "avg_latency_ms": 55.5,
        "sample_sufficient": True,
    }


def test_synonym_and_reuse_intent_surface_routed_programs_without_matching_unrelated():
    report = program("report-1", "生成质量日报", outputs=["质量日报"])
    disabled = program("draft-1", "整理周报", routed=False)

    assert [item["id"] for item in select_program_candidates("帮我制作一份质量报表", [report, disabled])] == ["report-1"]
    assert [item["id"] for item in select_program_candidates("用上次的流程再来一次", [report, disabled])] == ["report-1"]
    assert select_program_candidates("今天天气怎样", [report, disabled]) == []


def test_explicit_program_command_resolves_readable_capability_alias():
    from app.program.router import ProgramRouter
    from app.program.schema import ProgramArtifact

    art = ProgramArtifact(id="task-abc123", capability="生成质量日报", nodes=[])
    assert ProgramRouter.decide("@program 生成质量日报", [art]) == "task-abc123"
    assert ProgramRouter.decide("@program task-abc123", [art]) == "task-abc123"


def test_promote_program_parameterizes_candidate_for_llm_smart_reuse(tmp_path, monkeypatch):
    from app.program.schema import ProgramArtifact
    from tests.test_program_lifecycle import build_task_engine, finish

    engine, _, _, _, _ = build_task_engine(tmp_path, monkeypatch)
    seen = []

    def analyze_file(path: str, limit: int = 5) -> str:
        seen.append((path, limit))
        return f"analyzed {path} ({limit})"

    engine.registry.register(analyze_file, read_only=True)
    candidate = ProgramArtifact.model_validate({
        "id": "task-cand001",
        "version": 1,
        "capability": "分析项目文件",
        "task": {"description": "分析 README.md"},
        "nodes": [
            {"id": "step_0", "kind": "tool", "tool": "analyze_file", "args": {"path": "README.md", "limit": 5}},
            {"id": "done", "kind": "answer", "template": "完成：{{step_0.output}}"},
        ],
        "edges": [["step_0", "done"]],
        "provenance": {"compiled_by": "auto", "source_task": "分析 README.md", "run_verified": True},
    })
    engine.register_program(candidate, persist=False)
    assert "task-cand001" not in engine._routable_programs

    promoted = engine.promote_program("task-cand001", parameterize=True)
    assert promoted["ok"] is True
    assert promoted["routed"] is True
    assert promoted["parameterized"] is True
    assert set(promoted["input_schema"]["properties"].keys()) == {"input_path", "limit"}
    assert "task-cand001" in engine._routable_programs

    selected = select_program_candidates("帮我梳理新的目标文件", engine.list_programs())
    assert [item["id"] for item in selected] == ["task-cand001"]

    async def scenario():
        try:
            res = await engine.run_program(
                "task-cand001", "reuse-1", "分析 docs/architecture.md",
                arguments={"input_path": "docs/architecture.md", "limit": 10},
            )
            assert not res.get("error"), res
            assert res["program"]["status"] == "verified", res
            assert "architecture.md" in res["reply"]
            assert len(seen) == 1 and seen[0][1] == 10
            assert seen[0][0].replace("\\", "/").endswith("docs/architecture.md")
        finally:
            await finish(engine)

    asyncio.run(scenario())


def test_zero_manual_step_auto_capture_parameterizes_and_llm_autonomously_reuses(tmp_path, monkeypatch):
    from synapse_agent import LLMResult
    from tests.test_program_lifecycle import build_task_engine, finish

    engine, adapter, calls, source, output = build_task_engine(tmp_path, monkeypatch)
    other = tmp_path / "other.txt"
    other.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    other_out = tmp_path / "other_report.json"

    async def scenario():
        try:
            # 1) First task runs normally — zero manual save/promote/keyword calls.
            first = await engine.run("auto-s1", "统计 input.txt 的行数并生成 report.json 报告")
            assert not first.get("error"), first
            auto_prog = first.get("auto_program")
            assert auto_prog and auto_prog["automatic"] is True
            pid = auto_prog["id"]
            art = engine._programs[pid]
            assert art.input_schema and {"input_path", "source", "output_path"}.issubset(art.input_schema["properties"])

            # 2) New conversation asks naturally for a different file: LLM automatically sees
            #    the auto-learned program in its directory and calls program_call with new args.
            async def llm_reuse(messages, **kwargs):
                tools = [m for m in messages if m.get("role") == "tool"]
                if not tools:
                    directory = next(
                        str(m.get("content"))
                        for m in messages
                        if m["role"] == "system" and pid in str(m.get("content"))
                    )
                    assert '"input_schema"' in directory
                    return LLMResult(
                        content="",
                        model="fixture",
                        tool_calls=[{
                            "id": "call-auto-reuse",
                            "type": "function",
                            "function": {
                                "name": "program_call",
                                "arguments": json.dumps({
                                    "program_id": pid,
                                    "input": "帮我把 other.txt 整理成 other_report.json 报表",
                                    "arguments": {
                                        "input_path": str(other),
                                        "source": str(other),
                                        "output_path": str(other_out),
                                    },
                                }),
                            },
                        }],
                        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    )
                assert '"status": "completed"' in tools[-1]["content"], tools[-1]["content"]
                return LLMResult(
                    content="已自动复用之前的流程完成 other.txt 统计",
                    model="fixture",
                    usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                )

            adapter.chat = llm_reuse
            second = await engine.run("auto-s2", "帮我把 other.txt 整理成 other_report.json 报表")
            assert second["reply"] == "已自动复用之前的流程完成 other.txt 统计", second
            assert json.loads(other_out.read_text(encoding="utf-8")) == {"count": 4}
        finally:
            await finish(engine)

    asyncio.run(scenario())


def test_read_write_parameterization_inserts_llm_synthesis_and_blocks_static_large_write():
    from app.program.lifecycle import extract_parameterizable_schema
    from synapse_agent.tools import ToolRegistry

    reg = ToolRegistry()

    def read_file(path: str) -> str:
        return f"contents of {path}"

    def write_file(path: str, content: str) -> str:
        return f"wrote {path}"

    def code_exec(code: str, timeout: int = 30) -> str:
        return "executed"

    reg.register(read_file, read_only=True)
    reg.register(write_file, read_only=False)
    reg.register(code_exec, read_only=False)

    # Case A: read_file -> write_file -> read_file(verify same output) deduplicates output_path,
    # inserts synth_step_1 llm_call node, and ignores mechanical args like timeout
    nodes = [
        {"id": "step_0", "kind": "tool", "tool": "read_file", "args": {"path": "demo_a.txt"}},
        {"id": "step_1", "kind": "tool", "tool": "write_file", "args": {"path": "report_a.md", "content": "旧统计报告 " * 60}},
        {"id": "step_2", "kind": "tool", "tool": "read_file", "args": {"path": "report_a.md"}},
        {"id": "done", "kind": "answer", "template": "ok"},
    ]
    schema, param_nodes = extract_parameterizable_schema(nodes, reg)
    assert set(schema["properties"].keys()) == {"input_path", "output_path"}
    assert "content" not in schema["properties"]
    assert [n["id"] for n in param_nodes] == ["step_0", "synth_step_1", "step_1", "step_2", "done"]
    assert param_nodes[1]["kind"] == "llm_call"
    assert "{{step_0.output}}" in param_nodes[1]["prompt"]
    assert param_nodes[2]["args"]["content"] == "{{synth_step_1.output}}"
    assert param_nodes[2]["args"]["path"] == "{{inputs.output_path}}"
    assert param_nodes[3]["args"]["path"] == "{{inputs.output_path}}"

    # Case B: code_exec is NOT treated as file-write content synthesis, and timeout is skipped
    exec_nodes = [
        {"id": "step_0", "kind": "tool", "tool": "read_file", "args": {"path": "demo_a.txt"}},
        {"id": "step_1", "kind": "tool", "tool": "code_exec", "args": {"code": "print(1)", "timeout": 30}},
        {"id": "done", "kind": "answer", "template": "ok"},
    ]
    exec_schema, exec_param_nodes = extract_parameterizable_schema(exec_nodes, reg)
    assert "timeout" not in exec_schema["properties"]
    assert all(n["kind"] != "llm_call" for n in exec_param_nodes)

    # Case C: standalone fixture write_file without preceding read refuses parameterization
    static_nodes = [
        {"id": "step_0", "kind": "tool", "tool": "write_file", "args": {"path": "app.html", "content": "<html>" + ("x" * 300) + "</html>"}},
        {"id": "done", "kind": "answer", "template": "ok"},
    ]
    static_schema, _ = extract_parameterizable_schema(static_nodes, reg)
    assert static_schema == {}


def test_memory_vector_cache_and_batched_ensure_vecs(tmp_path):
    from app.memory.store import MemoryStore

    store = MemoryStore(str(tmp_path / "mem.db"))
    embed_calls = []

    def fake_embed(text: str):
        embed_calls.append(text)
        return [1.0, 0.0] if "架构" in text else [0.0, 1.0]

    store.set_embed_fn(fake_embed)
    store.add("fact", "项目采用 FastAPI 架构设计", source="user")
    store.add("fact", "今天天气不错", source="user")
    store.add_scene("t1", "讨论 FastAPI 架构优化")
    store._ensure_vecs(limit=10)
    store._ensure_scene_vecs(limit=10)
    assert len(embed_calls) == 3

    hits = store.search("系统架构", k=2)
    assert hits and "架构" in hits[0]["content"]
    scene_hits = store._scene_vec_hits("系统架构", k=2, min_sim=0.5, limit=10)
    assert scene_hits and "架构" in scene_hits[0]["digest"]
    # Second search reuses cached parsed vectors
    assert len(store._vec_cache_store()) >= 3
    hits2 = store.search("系统架构", k=2)
    assert hits2 and hits2[0]["id"] == hits[0]["id"]



