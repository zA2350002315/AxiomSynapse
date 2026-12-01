import sqlite3

from scripts.bench_real_ops_report import compare_summaries, daily_report, summarize_runs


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
