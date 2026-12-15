"""Compare ordinary tool use with dynamic selection of complementary programs."""
from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import re
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.bench_real_ops_report import daily_report, summarize_runs

REPORT_FIELDS = (
    ("report_day", "日期"),
    ("event_count", "运行事件数"),
    ("thread_count", "会话数"),
    ("ok_events", "成功事件数"),
    ("error_events", "失败事件数"),
    ("total_tokens", "Token 总数"),
    ("avg_duration_ms", "平均耗时 (ms)"),
)
REPORT_LABELS = {
    "report_day": ("日期", "报告日期"),
    "event_count": ("运行事件数", "总事件数", "事件总数", "事件数"),
    "thread_count": ("会话数", "会话"),
    "ok_events": ("成功事件数", "成功事件", "成功数"),
    "error_events": ("失败事件数", "失败事件", "失败数", "错误事件数"),
    "total_tokens": ("Token 总数", "总 Token 数", "Token 数"),
    "avg_duration_ms": ("平均耗时 (ms)", "平均耗时(ms)", "平均耗时（ms）",
                        "平均耗时", "平均时长 (ms)", "平均时长"),
}
SCENARIOS = ("single", "composition", "fallback")


def summarize_scenarios(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize each task type across all selected real-ledger dates."""
    summaries = {}
    for scenario in SCENARIOS:
        summaries[scenario] = {}
        for arm in ("baseline", "dynamic"):
            rows = [row for row in runs
                    if row["scenario"] == scenario and row["arm"] == arm]
            summaries[scenario][arm] = summarize_runs(rows)
            summaries[scenario][arm]["chain_success_rate"] = (
                sum(row["chain_correct"] for row in rows) / len(rows)
                if arm == "dynamic" else None)
    return summaries


def format_report(metrics: dict[str, Any]) -> str:
    rows = "\n".join(f"| {label} | {metrics[key]} |" for key, label in REPORT_FIELDS)
    return f"# AxiomSynapse 运行质量日报\n\n| 指标 | 数值 |\n|---|---:|\n{rows}"


def is_report_correct(text: str, expected: dict[str, Any]) -> bool:
    rows = [[cell.strip().strip("*`") for cell in line.split("|") if cell.strip()]
            for line in (text or "").splitlines() if "|" in line]
    for key, _ in REPORT_FIELDS:
        labels = {re.sub(r"[\s,，]+", "", label).casefold() for label in REPORT_LABELS[key]}
        matched = False
        for row in rows:
            label = re.sub(r"[\s,，]+", "", row[0]).casefold()
            if label not in labels or len(row) < 2:
                continue
            value = re.sub(r"[,，]", "", row[1])
            target = expected[key]
            if isinstance(target, (int, float)) and not isinstance(target, bool):
                number = re.search(r"-?\d+(?:\.\d+)?", value)
                matched = bool(number and float(number.group()) == float(target))
            else:
                matched = re.sub(r"\s+", "", value).casefold() == str(target).casefold()
            if matched:
                break
        if not matched:
            return False
    return True


def is_query_correct(value: Any, expected: dict[str, Any]) -> bool:
    value = json_object(value)
    return isinstance(value, dict) and value == expected


def json_object(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        value = "\n".join(block.get("text", "") for block in value if isinstance(block, dict))
    if not isinstance(value, str):
        return None
    for offset, char in enumerate(value):
        if char == "{":
            try:
                payload, _ = json.JSONDecoder().raw_decode(value[offset:])
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                return payload
    return None


def program_call_results(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for message in messages:
        if message.get("role") != "tool":
            continue
        payload = json_object(message.get("content"))
        if payload and payload.get("program_id"):
            results.append(payload)
    return results


def program_artifacts() -> list[dict[str, Any]]:
    day_schema = {"type": "object", "properties": {
        "day": {"type": "string", "format": "date"}},
        "required": ["day"], "additionalProperties": False}
    metrics_schema = {"type": "object", "properties": {
        "metrics_json": {"type": "string", "description": "daily-metrics 程序返回的 JSON"}},
        "required": ["metrics_json"], "additionalProperties": False}
    return [
        {"id": "daily-metrics", "task": {"description": "查询指定日期的运行质量指标"},
         "capability": "只读查询某日 AxiomSynapse 运行账本，返回七项汇总 JSON",
         "outputs": ["含日期、事件数、会话数、成功/失败数、Token 和平均耗时的 JSON"],
         "input_schema": day_schema,
         "nodes": [{"id": "query", "kind": "tool", "tool": "query_daily_metrics",
                    "args": {"day": "{{inputs.day}}"}},
                   {"id": "done", "kind": "answer", "template": "{{query.output}}"}],
         "edges": [["query", "done"]]},
        {"id": "daily-report", "task": {"description": "将运行质量指标格式化为日报"},
         "capability": "把 daily-metrics 返回的汇总 JSON 格式化为中文 Markdown 日报",
         "preconditions": ["已取得 daily-metrics 程序返回的指标 JSON"],
         "outputs": ["包含全部七项指标的 Markdown 表格"],
         "input_schema": metrics_schema,
         "nodes": [{"id": "format", "kind": "tool", "tool": "format_daily_metrics",
                    "args": {"metrics_json": "{{inputs.metrics_json}}"}},
                   {"id": "done", "kind": "answer", "template": "{{format.output}}"}],
         "edges": [["format", "done"]]},
    ]


class ScriptedModel:
    """Offline wiring check; its fixed choices do not measure model selection quality."""
    model = "scripted-composition"

    def __init__(self, arm: str) -> None:
        self.arm = arm
        self.agent = None
        self.index = 0

    async def chat(self, messages, **kwargs):
        from synapse_agent import LLMResult

        user = next((str(message.get("content") or "") for message in messages
                     if message.get("role") == "user"), "")
        if "解释程序复用" in user:
            return LLMResult(content="程序复用可重复使用已验证的执行流程。", model=self.model,
                             usage={"prompt_tokens": 87, "completion_tokens": 32, "total_tokens": 119})
        day = re.search(r"20\d{2}-\d{2}-\d{2}", user).group()
        program_results = program_call_results(messages)
        tool_messages = [message for message in messages if message.get("role") == "tool"]
        call = None
        if self.arm == "dynamic":
            if not program_results:
                call = ("program_call", {"program_id": "daily-metrics", "input": "查询日报指标",
                                           "arguments": {"day": day}})
            elif ("生成 Markdown 日报" in user
                  and program_results[-1].get("program_id") == "daily-metrics"):
                call = ("program_call", {"program_id": "daily-report", "input": "格式化日报",
                                           "arguments": {"metrics_json": program_results[-1].get("reply", "")}})
            else:
                return LLMResult(content=str(program_results[-1].get("reply") or ""), model=self.model,
                                 usage={"prompt_tokens": 87, "completion_tokens": 32, "total_tokens": 119})
        elif not tool_messages:
            call = ("query_daily_metrics", {"day": day})
        elif "生成 Markdown 日报" in user and len(tool_messages) == 1:
            call = ("format_daily_metrics", {"metrics_json": tool_messages[-1].get("content", "")})
        else:
            return LLMResult(content=str(tool_messages[-1].get("content") or ""), model=self.model,
                             usage={"prompt_tokens": 87, "completion_tokens": 32, "total_tokens": 119})
        self.index += 1
        return LLMResult(content="", model=self.model, tool_calls=[{
            "id": f"bench-{self.index}", "type": "function",
            "function": {"name": call[0], "arguments": json.dumps(call[1], ensure_ascii=False)},
        }], usage={"prompt_tokens": 87, "completion_tokens": 32, "total_tokens": 119})


def _tasks(day: str) -> dict[str, str]:
    return {
        "single": f"查询 {day} 的运行质量指标，只返回 JSON，不生成日报。",
        "composition": f"查询 {day} 的运行质量指标，再生成 Markdown 日报，包含全部指标。",
        "fallback": "解释程序复用是什么，不访问运行账本，也不调用日报程序。",
    }


def _make_agent(root: Path, db_path: Path, arm: str, model: str, adapter=None):
    from app.agent_engine import ToolAgent
    from app.memory.store import MemoryStore
    from app.services.structured import ToolContext, with_context
    from app.tools_builtin.kernel import program_call, program_inspect
    from synapse_agent import ToolRegistry

    agent = ToolAgent(model=model, llm_adapter=adapter, echo=False,
                      memory=MemoryStore(root / f"memory-{arm}.db"), hitl_mode="full",
                      enable_planning=False, enable_verification=False, max_steps=12)
    if isinstance(adapter, ScriptedModel):
        adapter.agent = agent
    agent.registry = ToolRegistry()

    def query_daily_metrics(day: str) -> str:
        return json.dumps(daily_report(db_path, day), ensure_ascii=False)

    def format_daily_metrics(metrics_json: str) -> str:
        metrics = json_object(metrics_json)
        if metrics is None:
            raise ValueError("日报指标必须是 JSON 对象")
        return format_report(metrics)

    agent.registry.register(query_daily_metrics, read_only=True)
    agent.registry.register(format_daily_metrics, read_only=True)
    tool_context = ToolContext(agent=agent, env=dict(os.environ), started_at=time.time())
    agent.registry.register(with_context(program_inspect, tool_context), read_only=True)
    agent.registry.register(with_context(program_call, tool_context), read_only=False)
    agent.enable_program_routing = True
    async def no_distillation(*args, **kwargs):
        return None
    agent._maybe_distill_conversation = no_distillation
    agent._build_graph()
    if arm == "dynamic":
        for artifact in program_artifacts():
            agent.register_program(artifact, acceptance_passed=True, persist=False)
    return agent


async def _run_once(agent, arm: str, scenario: str, day: str, expected: dict[str, Any], run_id: str):
    task = _tasks(day)[scenario]
    started = time.monotonic()
    response = await agent.run(f"composition-{run_id}-{arm}-{scenario}", task)
    state = agent.sessions.get(f"composition-{run_id}-{arm}-{scenario}")
    chain = program_call_results((state.messages if state else []) or [])
    if scenario == "single":
        delivered = (chain[-1].get("reply") if arm == "dynamic" and chain
                     else response.get("reply", ""))
        correct = is_query_correct(delivered, expected)
        required_chain = ["daily-metrics"]
    elif scenario == "composition":
        correct = is_report_correct(response.get("reply", ""), expected)
        required_chain = ["daily-metrics", "daily-report"]
    else:
        correct = "复用" in str(response.get("reply") or "")
        required_chain = []
    selected = [call.get("args", {}).get("program_id") for call in
                (state.tool_calls_log or []) if call.get("name") == "program_call"] if state else []
    tool_trace = [{"tool": call.get("name"), "ok": call.get("ok"),
                   "error_code": call.get("error_code")}
                  for call in (state.tool_calls_log or [])] if state else []
    return {
        "day": day, "scenario": scenario, "arm": arm,
        "elapsed_s": round(time.monotonic() - started, 3),
        "total_tokens": int(response.get("total_tokens") or 0),
        "correct": bool(correct and not response.get("error")),
        "delivered_reply": response.get("reply") or "",
        "program_results": chain,
        "selected_chain": selected,
        "chain_correct": selected == required_chain and all(item.get("status") == "completed" for item in chain),
        "tool_calls": len(state.tool_calls_log or []) if state else 0,
        "tool_trace": tool_trace,
        "error": response.get("error"),
    }


async def _close(agent) -> None:
    if agent._bg_tasks:
        await asyncio.gather(*list(agent._bg_tasks), return_exceptions=True)
    agent.saver.close()


async def _run_evaluation(root: Path, db_path: Path, model: str, offline: bool,
                          rounds: int, days: list[str],
                          expected_by_day: dict[str, dict[str, Any]], run_id: str):
    from synapse_agent import BaseLLMAdapter

    class OfflineAdapter(BaseLLMAdapter):
        model = "scripted-composition"
        def __init__(self, arm):
            self.script = ScriptedModel(arm)
        async def chat(self, messages, **kwargs):
            return await self.script.chat(messages, **kwargs)

    agents = {}
    runs = []
    setup_started = time.monotonic()
    try:
        for arm in ("baseline", "dynamic"):
            adapter = OfflineAdapter(arm) if offline else None
            agents[arm] = _make_agent(root, db_path, arm, model, adapter)
        program_setup_s = round(time.monotonic() - setup_started, 3)
        for day in days:
            for round_index in range(rounds):
                for scenario in SCENARIOS:
                    order = ("baseline", "dynamic") if round_index % 2 == 0 else ("dynamic", "baseline")
                    for arm in order:
                        runs.append(await _run_once(
                            agents[arm], arm, scenario, day, expected_by_day[day],
                            f"{run_id}-{day}-{round_index + 1}"))
        return runs, program_setup_s
    finally:
        await asyncio.gather(*(_close(agent) for agent in agents.values()), return_exceptions=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", action="append", help="可重复传入多个日期扩大真实数据集")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "ledger.db")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--offline", action="store_true", help="脚本模型机制检查，不代表真实模型选择质量")
    parser.add_argument("--model")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args(argv)
    if options.rounds < 1:
        parser.error("--rounds 必须大于 0")

    from app.config import load_dotenv_env
    for key, value in load_dotenv_env().items():
        os.environ.setdefault(key, value)
    model = "scripted-composition" if options.offline else options.model
    if not options.offline and not model:
        from app.models_config import configured_default_model
        model = configured_default_model()
    if not model:
        parser.error("未配置默认模型；离线机制检查请传 --offline")
    days = list(dict.fromkeys(options.day or ["2026-11-04"]))
    expected_by_day = {day: daily_report(options.db, day) for day in days}
    empty_days = [day for day, expected in expected_by_day.items()
                  if not expected["event_count"]]
    if empty_days:
        parser.error(f"以下日期没有账本事件：{', '.join(empty_days)}")

    run_id = datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    with tempfile.TemporaryDirectory(prefix="axiom-composition-") as directory:
        root = Path(directory).resolve()
        for name in ("TASK_DB", "ARTIFACTS_DB", "ARTIFACT_DB", "AUTOMATION_DB", "CHECKPOINT_DB",
                     "LEDGER_DB", "TRANSCRIPTS_DB", "MEMORY_PATH", "DURABLE_TASKS_DB",
                     "SESSION_CHECKPOINTS_DB", "ORCHESTRATION_HISTORY_DB"):
            os.environ["SA_" + name] = str(root / (name.lower() + ".db"))
        os.environ["SA_PROGRAMS_DIR"] = str(root / "programs")
        os.environ["SA_WORKDIR"] = str(root)
        runs, program_setup_s = asyncio.run(_run_evaluation(
            root, options.db, model, options.offline, options.rounds, days,
            expected_by_day, run_id))
        gc.collect()

    summaries = summarize_scenarios(runs)
    summaries_by_day = {
        day: summarize_scenarios([row for row in runs if row["day"] == day])
        for day in days
    }
    passed = all(row["correct"] for row in runs) and all(
        row["chain_correct"] for row in runs if row["arm"] == "dynamic")
    report = {
        "suite": "program-composition-v2",
        "mode": "scripted" if options.offline else "live-model",
        "dataset_kind": "real-ledger",
        "day": days[0],
        "event_count": expected_by_day[days[0]]["event_count"],
        "days": days,
        "event_counts": {day: expected["event_count"]
                         for day, expected in expected_by_day.items()},
        "model": model,
        "rounds_per_arm": options.rounds,
        "program_setup_s": program_setup_s,
        "program_authoring_cost": None,
        "summaries": summaries,
        "summaries_by_day": summaries_by_day,
        "runs": runs,
        "passed": passed,
        "limits": [
            "程序创建成本未计入：评测程序是手工预置的。",
            "offline 模式只验证调用链，不代表真实模型的选择质量或性能。" if options.offline else
            "多日评测扩大了日报数据覆盖，但仍不能外推到其他业务类型。",
            "真实模型用量记在本次隔离账本中，不写回或合并本机正式每日用量账本。" if not options.offline else
            "offline 模式的耗时和 Token 是脚本模拟值。",
        ],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    output = options.output or ROOT / "data" / "eval_reports" / "program-composition" / f"report_{run_id}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"passed": passed, "mode": report["mode"], "summaries": summaries,
                      "report": str(output)}, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
