import sqlite3

from scripts.bench_real_ops_report import (
    _write_markdown,
    compare_summaries,
    create_demo_ledger,
    daily_report,
    summarize_runs,
)


def test_daily_report_groups_text_timestamps_by_day(tmp_path):
    db = tmp_path / "ledger.db"
    with sqlite3.connect(db) as connection:
        connection.execute(
            "CREATE TABLE ledger_events ("
            "ts TEXT, thread_id TEXT, status TEXT, duration_ms REAL, total_tokens INTEGER)"
        )
        connection.executemany(
            "INSERT INTO ledger_events VALUES (?,?,?,?,?)",
            [
                ("2026-11-04T09:00:00", "a", "ok", 10, 5),
                ("2026-11-04T10:00:00", "a", "error", 20, 7),
                ("2026-11-04T11:00:00", "b", "ok", 30, 0),
                ("2026-11-05T09:00:00", "c", "ok", 99, 99),
            ],
        )

    assert daily_report(db, "2026-11-04") == {
        "report_day": "2026-11-04",
        "event_count": 3,
        "thread_count": 2,
        "ok_events": 2,
        "error_events": 1,
        "total_tokens": 12,
        "avg_duration_ms": 20.0,
    }


def test_summary_compares_speed_tokens_and_correctness():
    loop = summarize_runs([
        {"elapsed_s": 10.0, "total_tokens": 100, "correct": True},
        {"elapsed_s": 20.0, "total_tokens": 300, "correct": False},
    ])
    program = summarize_runs([
        {"elapsed_s": 2.0, "total_tokens": 0, "correct": True},
        {"elapsed_s": 4.0, "total_tokens": 0, "correct": True},
    ])

    assert loop["median_latency_s"] == 15.0
    assert loop["success_rate"] == 0.5
    assert loop["mean_tokens"] == 200
    assert compare_summaries(loop, program) == {
        "median_latency_reduction_pct": 80.0,
        "mean_token_reduction_pct": 100.0,
        "success_rate_delta_pp": 50.0,
    }


def test_synthetic_ledger_is_public_safe_and_repeatable(tmp_path):
    first, second = tmp_path / "first.db", tmp_path / "second.db"

    create_demo_ledger(first, "2026-11-04")
    create_demo_ledger(second, "2026-11-04")

    expected = {
        "report_day": "2026-11-04",
        "event_count": 12,
        "thread_count": 3,
        "ok_events": 10,
        "error_events": 2,
        "total_tokens": 330,
        "avg_duration_ms": 65.0,
    }
    assert daily_report(first, "2026-11-04") == expected
    assert daily_report(second, "2026-11-04") == expected


def test_synthetic_report_does_not_claim_real_business_evidence(tmp_path):
    summary = {
        "success_rate": 1.0,
        "median_latency_s": 1.0,
        "p95_latency_s": 1.0,
        "mean_tokens": 0,
        "latency_cv": 0,
    }
    report = {
        "dataset_kind": "synthetic",
        "day": "2026-11-04",
        "expected": {"event_count": 12},
        "summary": {"loop": summary, "program": summary},
        "comparison": {
            "median_latency_reduction_pct": 0,
            "mean_token_reduction_pct": 0,
            "success_rate_delta_pp": 0,
        },
        "verdict": {"claim_supported": False},
        "seed": {"elapsed_s": 1, "total_tokens": 119},
        "probes": {"changed_day": {"correct": True}, "invalid_input_rejected": True},
    }
    output = tmp_path / "report.md"

    _write_markdown(output, report)

    text = output.read_text(encoding="utf-8")
    assert "合成账本" in text
    assert "不代表真实业务" in text
    assert "真实 `ledger.db`" not in text
