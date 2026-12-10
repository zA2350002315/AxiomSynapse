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
