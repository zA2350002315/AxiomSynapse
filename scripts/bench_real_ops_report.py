"""真实运行质量日报：普通 Agent 与参数化程序复用 A/B 基准。"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DAILY_SQL = (
    "SELECT ? AS report_day, COUNT(*) AS event_count, "
    "COUNT(DISTINCT thread_id) AS thread_count, "
    "SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS ok_events, "
    "SUM(CASE WHEN status='error' THEN 1 ELSE 0 END) AS error_events, "
    "COALESCE(SUM(total_tokens),0) AS total_tokens, "
    "ROUND(AVG(duration_ms),1) AS avg_duration_ms "
    "FROM ledger_events WHERE substr(ts,1,10)=?"
)
REPORT_KEYS = (
    "report_day", "event_count", "thread_count", "ok_events",
    "error_events", "total_tokens", "avg_duration_ms",
)


def daily_report(db_path: str | Path, day: str) -> dict[str, Any]:
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(DAILY_SQL, [day, day]).fetchone()
    return {key: row[key] for key in REPORT_KEYS}


def create_demo_ledger(db_path: str | Path, day: str) -> None:
    """Create a small deterministic ledger for the public, synthetic A/B example."""
    report_day = date.fromisoformat(day)
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE IF EXISTS ledger_events")
        connection.execute(
            "CREATE TABLE ledger_events (ts TEXT, thread_id TEXT, status TEXT, "
            "duration_ms INTEGER, total_tokens INTEGER)"
        )
        statuses = ["ok", "ok", "error", "ok", "ok", "error", "ok", "ok", "ok", "ok", "ok", "ok"]
        start = datetime.combine(report_day, datetime.min.time()).replace(hour=9)
        connection.executemany(
            "INSERT INTO ledger_events VALUES (?, ?, ?, ?, ?)",
            [(f"{(start + timedelta(minutes=index)).isoformat()}",
              f"demo-thread-{index % 3 + 1}", status, (index + 1) * 10, index * 5)
             for index, status in enumerate(statuses)],
        )


def summarize_runs(rows: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = [float(row["elapsed_s"]) for row in rows]
    tokens = [int(row.get("total_tokens") or 0) for row in rows]
    correct = sum(bool(row.get("correct")) for row in rows)
    mean_latency = statistics.fmean(latencies)
    return {
        "runs": len(rows),
        "correct_runs": correct,
        "success_rate": correct / len(rows),
        "median_latency_s": round(statistics.median(latencies), 3),
        "p95_latency_s": round(_percentile(latencies, 0.95), 3),
        "mean_latency_s": round(mean_latency, 3),
        "latency_cv": round(statistics.pstdev(latencies) / mean_latency, 4) if mean_latency else 0.0,
        "total_tokens": sum(tokens),
        "mean_tokens": round(statistics.fmean(tokens), 1),
    }


def compare_summaries(loop: dict[str, Any], program: dict[str, Any]) -> dict[str, float]:
    return {
        "median_latency_reduction_pct": _reduction(
            loop["median_latency_s"], program["median_latency_s"]),
        "mean_token_reduction_pct": _reduction(loop["mean_tokens"], program["mean_tokens"]),
        "success_rate_delta_pp": round(
            (program["success_rate"] - loop["success_rate"]) * 100, 2),
    }


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    index = (len(ordered) - 1) * percentile
    lower, upper = math.floor(index), math.ceil(index)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower)


def _reduction(baseline: float, candidate: float) -> float:
    return round((baseline - candidate) / baseline * 100, 2) if baseline else 0.0


def _request(base: str, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        base.rstrip("/") + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {path}: {detail[:500]}") from exc
    if isinstance(body, dict) and body.get("ok") is False:
        raise RuntimeError(f"{path}: {body.get('error') or body}")
    return body.get("data", body) if isinstance(body, dict) else body


def _session(base: str, thread_id: str) -> dict[str, Any]:
    return _request(base, "GET", "/api/program?thread_id=" + urllib.parse.quote(thread_id))["session"]


def _query_row(session: dict[str, Any]) -> dict[str, Any] | None:
    query = session.get("query_result")
    if not query:
        return None
    result = json.loads(query["content"])
    rows = result.get("rows") if isinstance(result, dict) else None
    if not isinstance(rows, list) or len(rows) != 1:
        return None
    return {key: rows[0].get(key) for key in REPORT_KEYS}


def _run_once(
    base: str,
    kind: str,
    program_id: str,
    thread_id: str,
    task: str,
    expected: dict[str, Any],
    model: str,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    payload = {
        "action": "baseline" if kind == "loop" else "run",
        "program_id": program_id,
        "thread_id": thread_id,
        "message": task,
        "model": model,
    }
    if arguments is not None:
        payload["arguments"] = arguments
    try:
        result = _request(base, "POST", "/api/program", payload)
        row = _query_row(_session(base, thread_id))
        error = result.get("error") or (None if row is not None else "没有可机器核验的单次查询结果")
    except Exception as exc:  # benchmark records failures instead of hiding them
        result, row, error = {}, None, f"{type(exc).__name__}: {exc}"
    return {
        "thread_id": thread_id,
        "elapsed_s": round(time.monotonic() - started, 3),
        "total_tokens": int(result.get("total_tokens") or 0),
        "input_tokens": int(result.get("input_tokens") or 0),
        "correct": row == expected and error is None,
        "row": row,
        "error": error,
    }


def _seed_program(
    base: str,
    thread_id: str,
    task: str,
    expected: dict[str, Any],
    model: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    started = time.monotonic()
    result = _request(base, "POST", "/api/chat", {
        "thread_id": thread_id,
        "mode": "code",
        "model": model,
        "messages": [{"role": "user", "content": task}],
    })
    session = _session(base, thread_id)
    if _query_row(session) != expected:
        raise RuntimeError("种子 Agent 的查询结果与直接 SQL 标准答案不一致")
    if not session.get("can_save") or not session.get("query_result"):
        raise RuntimeError(f"种子执行不能保存为查询程序：{session.get('reason')}")
    saved = _request(base, "POST", "/api/program", {
        "action": "save_session",
        "thread_id": thread_id,
        "artifact_paths": [],
        "expected_sha256": {},
        "query_sha256": session["query_result"]["sha256"],
    })
    artifact = _request(base, "POST", "/api/program", {
        "action": "get", "program_id": saved["id"],
    })["artifact"]
    return {
        "elapsed_s": round(time.monotonic() - started, 3),
        "total_tokens": int(result.get("total_tokens") or 0),
        "input_tokens": int(result.get("input_tokens") or 0),
        "correct": True,
    }, artifact


def _default_arguments(artifact: dict[str, Any]) -> dict[str, Any]:
    properties = artifact.get("input_schema", {}).get("properties", {})
    return {key: value["default"] for key, value in properties.items() if "default" in value}


def _write_svg(path: Path, loop: dict[str, Any], program: dict[str, Any]) -> None:
    values = [loop["median_latency_s"], program["median_latency_s"], loop["mean_tokens"], program["mean_tokens"]]
    scales = [max(values[:2]) or 1, max(values[2:]) or 1]
    heights = [180 * values[0] / scales[0], 180 * values[1] / scales[0],
               180 * values[2] / scales[1], 180 * values[3] / scales[1]]
    labels = ["Agent latency", "Program latency", "Agent tokens", "Program tokens"]
    colors = ["#94a3b8", "#2563eb", "#94a3b8", "#2563eb"]
    bars = []
    for index, (height, value, label, color) in enumerate(zip(heights, values, labels, colors)):
        x = 70 + index * 175
        bars.append(
            f'<rect x="{x}" y="{250-height:.1f}" width="90" height="{height:.1f}" fill="{color}"/>'
            f'<text x="{x+45}" y="{240-height:.1f}" text-anchor="middle">{value:g}</text>'
            f'<text x="{x+45}" y="275" text-anchor="middle">{label}</text>'
        )
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="320" viewBox="0 0 800 320">'
        '<style>text{font:14px sans-serif;fill:#0f172a}</style>'
        '<text x="400" y="28" text-anchor="middle" font-size="18">Agent vs Program reuse</text>'
        '<line x1="45" y1="250" x2="755" y2="250" stroke="#cbd5e1"/>'
        + "".join(bars) + "</svg>", encoding="utf-8")


def _write_markdown(path: Path, report: dict[str, Any]) -> None:
    title = ("AxiomSynapse 合成账本 A/B 基准" if report.get("dataset_kind") == "synthetic"
             else "AxiomSynapse 真实运行质量日报 A/B 基准")
    if report.get("fatal_error"):
        text = f"# {title}\n\n实验失败：`{report['fatal_error']}`\n"
        path.write_text(text, encoding="utf-8")
        return
    loop, program, comparison = report["summary"]["loop"], report["summary"]["program"], report["comparison"]
    verdict = "支持" if report["verdict"]["claim_supported"] else "不完全支持"
    lines = [
        f"# {title}", "",
        f"**结论：{verdict}“程序复用更快、更省、且运行表现更可预测”。**", "",
        (f"数据源：合成账本，日期 `{report['day']}`，共 {report['expected']['event_count']} 条事件。"
         if report.get("dataset_kind") == "synthetic" else
         f"数据源：真实 `ledger.db`，封账日期 `{report['day']}`，共 {report['expected']['event_count']} 条事件。"), "",
        "| 指标 | 普通 Agent | 程序复用 |", "|---|---:|---:|",
        f"| 正确率 | {loop['success_rate']:.0%} | {program['success_rate']:.0%} |",
        f"| 中位耗时 | {loop['median_latency_s']:.3f}s | {program['median_latency_s']:.3f}s |",
        f"| P95 耗时 | {loop['p95_latency_s']:.3f}s | {program['p95_latency_s']:.3f}s |",
        f"| 平均 Token | {loop['mean_tokens']:.1f} | {program['mean_tokens']:.1f} |",
        f"| 耗时变异系数 | {loop['latency_cv']:.4f} | {program['latency_cv']:.4f} |", "",
        f"- 中位耗时降低：{comparison['median_latency_reduction_pct']:.2f}%",
        f"- 平均 Token 降低：{comparison['mean_token_reduction_pct']:.2f}%",
        f"- 正确率变化：{comparison['success_rate_delta_pp']:+.2f} 个百分点",
        f"- 程序创作成本：{report['seed']['elapsed_s']:.3f}s / {report['seed']['total_tokens']} tokens", "",
        "## 反向证伪", "",
        f"- 变更日期参数后仍返回正确结果：{'通过' if report['probes']['changed_day']['correct'] else '失败'}",
        f"- 非法参数被拒绝且未伪装成功：{'通过' if report['probes']['invalid_input_rejected'] else '失败'}", "",
        "## 边界", "",
        ("- 这是合成数据上的单机、单模型、单个只读 SQLite 任务对比，不代表真实业务。"
         if report.get("dataset_kind") == "synthetic" else
         "- 这是单机、单模型、单个只读 SQLite 日报任务的 10+10 次对比，不代表所有业务。"),
        "- Token 来自模型响应中的用量字段，不是服务商账单金额。",
        "- 正确性由同一封账数据的直接只读 SQL 独立计算。",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--day", required=True)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--demo-data", action="store_true", help="使用可公开复现的合成账本；仍会调用真实模型并产生费用")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "data" / "eval_reports" / "real-business")
    options = parser.parse_args()
    date.fromisoformat(options.day)
    if options.rounds < 2:
        parser.error("--rounds must be at least 2")
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    if options.demo_data and options.db is not None:
        parser.error("--demo-data 会在 build/ 中创建合成数据，不可与 --db 同用")
    if options.demo_data:
        options.db = ROOT / "build" / f"ledger-demo-{run_id}.db"
        create_demo_ledger(options.db, options.day)
    else:
        options.db = options.db or ROOT / "data" / "ledger.db"

    options.out_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "run_id": run_id,
        "day": options.day,
        "rounds_per_arm": options.rounds,
        "dataset_kind": "synthetic" if options.demo_data else "real",
        "source_db": str(options.db.resolve()),
        "expected": daily_report(options.db, options.day),
        "runs": {"loop": [], "program": []},
        "cleanup": [],
    }
    if not report["expected"]["event_count"]:
        raise SystemExit(f"{options.day} 没有 ledger 事件")

    sessions: list[str] = []
    program_id: str | None = None
    routing_before = False
    try:
        models = _request(options.base, "GET", "/api/models")
        model = models["default"]
        report["model"] = model
        routing_before = bool(_request(options.base, "GET", "/api/program")["routing_enabled"])
        sql_literal = DAILY_SQL.replace('"', '\\"')
        task = (
            f"生成 AxiomSynapse {options.day} 运行质量日报。只调用一次 db_query，"
            f"db_path 使用 {options.db.resolve()}，sql 必须完整使用：\"{sql_literal}\"，"
            f"params 使用 [\"{options.day}\", \"{options.day}\"]。"
            "返回查询结果，不使用其他工具，不写入数据库。"
        )
        seed_thread = f"bench-real-{run_id}-seed"
        sessions.append(seed_thread)
        report["seed"], artifact = _seed_program(
            options.base, seed_thread, task, report["expected"], model)
        program_id = artifact["id"]
        report["program"] = artifact

        for round_index in range(options.rounds):
            order = ("loop", "program") if round_index % 2 == 0 else ("program", "loop")
            for kind in order:
                thread_id = f"bench-real-{run_id}-{kind}-{round_index + 1}"
                sessions.append(thread_id)
                row = _run_once(
                    options.base, kind, program_id, thread_id, task,
                    report["expected"], model)
                report["runs"][kind].append(row)
                print(
                    f"round {round_index + 1:02d} {kind}: "
                    f"{row['elapsed_s']:.3f}s {row['total_tokens']}tok "
                    f"correct={row['correct']}", flush=True)

        report["summary"] = {
            kind: summarize_runs(report["runs"][kind]) for kind in ("loop", "program")
        }
        report["comparison"] = compare_summaries(
            report["summary"]["loop"], report["summary"]["program"])

        arguments = _default_arguments(artifact)
        probe_day = "2026-11-05" if options.day != "2026-11-05" else "2026-11-04"
        probe_arguments = dict(arguments)
        probe_arguments["params"] = [probe_day, probe_day]
        probe_thread = f"bench-real-{run_id}-probe-day"
        sessions.append(probe_thread)
        changed = _run_once(
            options.base, "program", program_id, probe_thread, task,
            daily_report(options.db, probe_day), model, probe_arguments)
        invalid_arguments = dict(arguments)
        invalid_arguments["params"] = "not-an-array"
        invalid_thread = f"bench-real-{run_id}-probe-invalid"
        sessions.append(invalid_thread)
        invalid = _run_once(
            options.base, "program", program_id, invalid_thread, task,
            report["expected"], model, invalid_arguments)
        report["probes"] = {
            "changed_day": changed,
            "invalid_input_rejected": bool(invalid["error"] and not invalid["correct"]),
            "invalid_input": invalid,
        }
        loop_summary, program_summary = report["summary"]["loop"], report["summary"]["program"]
        report["verdict"] = {
            "faster": report["comparison"]["median_latency_reduction_pct"] > 0,
            "cheaper": report["comparison"]["mean_token_reduction_pct"] > 0,
            "correctness_not_worse": program_summary["success_rate"] >= loop_summary["success_rate"],
            "more_predictable": program_summary["latency_cv"] < loop_summary["latency_cv"],
        }
        report["verdict"]["claim_supported"] = all(report["verdict"].values())
    except Exception as exc:
        report["fatal_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if program_id:
            try:
                _request(options.base, "POST", "/api/program", {
                    "action": "delete", "program_id": program_id})
            except Exception as exc:
                report["cleanup"].append(f"program cleanup failed: {exc}")
        try:
            _request(options.base, "POST", "/api/program", {
                "action": "set_routing", "enabled": routing_before})
        except Exception as exc:
            report["cleanup"].append(f"routing restore failed: {exc}")
        for thread_id in sessions:
            try:
                _request(options.base, "DELETE", "/api/sessions/" + urllib.parse.quote(thread_id))
            except Exception as exc:
                report["cleanup"].append(f"session cleanup failed {thread_id}: {exc}")

    json_path = options.out_dir / f"report-{run_id}.json"
    md_path = options.out_dir / f"report-{run_id}.md"
    svg_path = options.out_dir / f"report-{run_id}.svg"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_markdown(md_path, report)
    if "summary" in report:
        _write_svg(svg_path, report["summary"]["loop"], report["summary"]["program"])
    print(f"REPORT_JSON={json_path}")
    print(f"REPORT_MD={md_path}")
    if svg_path.exists():
        print(f"REPORT_SVG={svg_path}")
    if report.get("fatal_error"):
        print("FATAL=" + report["fatal_error"])
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
