import json
import os
import sqlite3

from scripts.bench_program_composition import (
    format_report,
    is_query_correct,
    is_report_correct,
    main,
    program_call_results,
    program_artifacts,
    summarize_scenarios,
)


REPORT = {
    "report_day": "2026-11-04",
    "event_count": 268,
    "thread_count": 42,
    "ok_events": 260,
    "error_events": 8,
    "total_tokens": 12345,
    "avg_duration_ms": 65.3,
}


def test_report_format_is_stable_and_checks_every_metric():
    text = format_report(REPORT)

    assert "| 运行事件数 | 268 |" in text
    assert "| 平均耗时 (ms) | 65.3 |" in text
    assert is_report_correct(text, REPORT)
    assert not is_report_correct(text.replace("| 运行事件数 | 268 |", "| 运行事件数 | 267 |"), REPORT)


def test_report_acceptance_allows_equivalent_labels_and_number_formatting():
    text = """| 报告日期 | 2026-11-04 |
| 总事件数 | 268 |
| 会话 | 42 |
| 成功数 | 260 |
| 失败数 | 8 |
| 总 Token 数 | 12,345 |
| 平均耗时（ms） | 65.3 ms |"""

    assert is_report_correct(text, REPORT)


def test_query_acceptance_requires_exact_report_values():
    assert is_query_correct(json.dumps(REPORT, ensure_ascii=False), REPORT)
    assert is_query_correct(f"<tool_result> {json.dumps(REPORT)} </tool_result>", REPORT)
    wrong = {**REPORT, "error_events": 7}
    assert not is_query_correct(json.dumps(wrong), REPORT)


def test_program_chain_comes_from_completed_program_call_results():
    first = json.dumps({"program_id": "daily-metrics", "status": "completed", "reply": "{}"})
    second = json.dumps({"program_id": "daily-report", "status": "failed", "reply": ""})
    messages = [
        {"role": "tool", "content": "普通工具结果"},
        {"role": "tool", "content": f"<tool_result> {first} </tool_result>"},
        {"role": "tool", "content": f"<tool_result> {second} </tool_result>"},
    ]

    results = program_call_results(messages)

    assert [item["program_id"] for item in results] == ["daily-metrics", "daily-report"]
    assert [item["status"] for item in results] == ["completed", "failed"]


def test_composition_programs_return_their_tool_outputs():
    artifacts = program_artifacts()

    assert [artifact["id"] for artifact in artifacts] == ["daily-metrics", "daily-report"]
    assert all(artifact["nodes"][-1]["kind"] == "answer" for artifact in artifacts)


def test_scenario_summary_combines_dates_without_losing_task_type():
    runs = [
        {"day": "2026-11-01", "scenario": "single", "arm": "baseline",
         "elapsed_s": 1.0, "total_tokens": 10, "correct": True, "chain_correct": True},
        {"day": "2026-11-02", "scenario": "single", "arm": "baseline",
         "elapsed_s": 3.0, "total_tokens": 30, "correct": False, "chain_correct": False},
        {"day": "2026-11-01", "scenario": "single", "arm": "dynamic",
         "elapsed_s": 2.0, "total_tokens": 15, "correct": True, "chain_correct": True},
    ]
    for scenario in ("composition", "fallback"):
        for arm in ("baseline", "dynamic"):
            runs.append({"day": "2026-11-01", "scenario": scenario, "arm": arm,
                         "elapsed_s": 1.0, "total_tokens": 10,
                         "correct": True, "chain_correct": True})

    summaries = summarize_scenarios(runs)

    assert summaries["single"]["baseline"]["runs"] == 2
    assert summaries["single"]["baseline"]["success_rate"] == 0.5
    assert summaries["single"]["baseline"]["total_tokens"] == 40


def test_offline_benchmark_accepts_multiple_real_ledger_dates(tmp_path, monkeypatch):
    db_path = tmp_path / "ledger.db"
    output = tmp_path / "report.json"
    from scripts.bench_real_ops_report import create_demo_ledger
    create_demo_ledger(db_path, "2026-11-03")
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO ledger_events VALUES (?, ?, ?, ?, ?)",
            ("2026-11-04T09:00:00", "second-day", "ok", 10, 5),
        )
    for name in (
        "TASK_DB", "ARTIFACTS_DB", "ARTIFACT_DB", "AUTOMATION_DB", "CHECKPOINT_DB",
        "LEDGER_DB", "TRANSCRIPTS_DB", "MEMORY_PATH", "DURABLE_TASKS_DB",
        "SESSION_CHECKPOINTS_DB", "ORCHESTRATION_HISTORY_DB", "PROGRAMS_DIR", "WORKDIR",
    ):
        variable = "SA_" + name
        monkeypatch.setenv(variable, os.environ.get(variable, ""))

    assert main([
        "--db", str(db_path), "--day", "2026-11-03", "--day", "2026-11-04",
        "--offline", "--rounds", "1", "--output", str(output),
    ]) == 0

    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["days"] == ["2026-11-03", "2026-11-04"]
    assert report["summaries_by_day"]["2026-11-04"]["single"]["baseline"]["runs"] == 1
