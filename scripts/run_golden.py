"""Isolated file-task lifecycle evaluation. Default: configured live model; --offline: scripted model.

Reports include business correctness, routing negatives, checkpoint recovery and token usage.
All task files and databases live in a temporary directory, never in the running service.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import gc
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def summarize(results):
    executions = [run for result in results for run in result.get("runs", [])]
    negatives = [route for result in results for route in result.get("routes", []) if not route["expected"]]
    recoveries = [result["recovery_ok"] for result in results]
    def rate(values):
        return sum(values) / len(values) if values else None
    return {
        "success_rate": rate([run["passed"] for run in executions]),
        "executions": len(executions),
        "misroute_rate": rate([bool(route["actual"]) for route in negatives]),
        "negative_route_cases": len(negatives),
        "recovery_success_rate": rate(recoveries), "recovery_cases": len(recoveries),
        "invalidation_success_rate": rate([result["invalidation_ok"] for result in results]),
        "total_tokens": sum(run.get("total_tokens", 0) or 0 for run in executions),
        "elapsed_s": round(sum(run.get("elapsed_s", 0) for run in executions), 3),
        "currency_cost": None, "currency_cost_note": "未提供服务商账单价格，成本以实际 token 计量，不推算金额。",
    }


def fixtures():
    return [
        {"id": "line-count", "filename": "input.txt", "content": "alpha\nbeta\n",
         "changed": "alpha\nbeta\ngamma\n", "instruction": "统计输入文件的非空行数，生成 JSON，格式为 {\"count\":数字}",
         "expected": lambda text: {"count": len([line for line in text.splitlines() if line.strip()])}},
        {"id": "csv-total", "filename": "sales.csv", "content": "item,amount\na,12\nb,8\n",
         "changed": "item,amount\na,12\nb,8\nc,5\n", "instruction": "汇总 CSV 的 amount 列，生成 JSON，格式为 {\"total\":数字}",
         "expected": lambda text: {"total": sum(int(row["amount"]) for row in csv.DictReader(text.splitlines()))}},
        {"id": "markdown-index", "filename": "notes.md", "content": "# Alpha\ntext\n## Beta\n",
         "changed": "# Alpha\ntext\n## Beta\n## Gamma\n", "instruction": "提取 Markdown 标题文字，按原顺序生成 JSON，格式为 {\"headings\":[标题文字]}",
         "expected": lambda text: {"headings": [line.lstrip("#").strip() for line in text.splitlines() if line.startswith("#")]}},
    ]


async def recovery_case(engine, root):
    """Interrupt after a committed node, reload SQLite, resume via the real Durable handler."""
    from app import integration
    from app.durable_execution import executor as executor_module, task_manager as manager_module
    from app.durable_execution.executor import TaskExecutor
    from app.durable_execution.task_manager import TaskManager
    from synapse_agent import SynapseGraph, SynapseState
    from synapse_agent.core import checkpoint_observer
    marker = root / "recovery.txt"
    graph = SynapseGraph()
    @graph.node("first")
    async def first(state):
        marker.write_text("first\n", encoding="utf-8")
        return state
    @graph.node("second")
    async def second(state):
        with marker.open("a", encoding="utf-8") as stream:
            stream.write("second\n")
        state.final_output = "recovery complete"
        return state
    graph.add_edge("first", "second")
    graph.set_entry_point("first")
    manager = TaskManager(str(root / "recovery.db"))
    task = manager.create_task("recovery", {}, thread_id="golden-recovery", metadata={"auth_role": "admin"})
    manager.start_task(task.task_id)
    async def interrupt(graph, state, phase):
        if phase == "after_node" and state.next_node == "second":
            manager.save_checkpoint(task.task_id, thread_id=state.thread_id, step=state.step_count,
                                    node_name="second", state={"graph_state": state.model_dump(mode="json")},
                                    metadata={"phase": phase})
            raise asyncio.CancelledError()
    token = checkpoint_observer.set(interrupt)
    try:
        await graph.run(SynapseState(thread_id="golden-recovery"))
    except asyncio.CancelledError:
        pass
    finally:
        checkpoint_observer.reset(token)
    manager = TaskManager(str(root / "recovery.db"))
    executor = TaskExecutor(manager)
    manager_module._task_manager, executor_module._executor = manager, executor
    old_graph = engine.app
    engine.app = graph
    try:
        integration.init_durable_execution(lambda: engine)
        await executor.recover_on_startup()
        await asyncio.gather(*list(executor._running_tasks.values()))
        return (manager.get_task(task.task_id).status.value == "completed"
                and marker.read_text(encoding="utf-8") == "first\nsecond\n")
    finally:
        engine.app = old_graph


async def run_case(case, root, options, env):
    from app.agent_engine import ToolAgent
    from app.memory_store import MemoryStore
    from synapse_agent import BaseLLMAdapter, LLMResult, OpenAICompatibleAdapter, ToolRegistry
    from app.models_config import configured_default_model
    root.mkdir(parents=True)
    os.environ["SA_WORKDIR"] = str(root)
    source, output = root / case["filename"], root / "report.json"
    source.write_text(case["content"], encoding="utf-8")
    task = f"读取 {source}。{case['instruction']}。使用 write_file 写入 {output}。请实际执行并交付文件。"

    class ScriptedModel(BaseLLMAdapter):
        model = "scripted-golden"
        calls = 0
        async def chat(self, messages, **kwargs):
            step = self.calls % 3
            self.calls += 1
            if step == 2:
                return LLMResult(content="已生成实际报告，请检查文件。", model=self.model)
            name, args = (("read_file", {"path": str(source)}) if step == 0 else
                          ("write_file", {"path": str(output), "content": json.dumps(case["expected"](source.read_text(encoding="utf-8")), ensure_ascii=False)}))
            return LLMResult(content="", model=self.model, tool_calls=[{"id": f"call-{self.calls}",
                "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}])

    model = "scripted-golden" if options.offline else (options.model or configured_default_model())
    if not model:
        raise ValueError("请先配置默认模型或使用 --model；离线自检请显式传入 --offline。")
    adapter = ScriptedModel() if options.offline else None
    if not options.offline and options.base_url:
        key = env.get("ARK_API_KEY")
        if not key:
            raise ValueError("使用 --base-url 时需要 ARK_API_KEY")
        adapter = OpenAICompatibleAdapter(api_key=key, model=model.split("/", 1)[-1], base_url=options.base_url)
    engine = ToolAgent(model=model, llm_adapter=adapter, env=env, echo=False,
                       memory=MemoryStore(root / "memory.db"), hitl_mode="full",
                       enable_planning=False, enable_verification=False, max_steps=0)
    engine.registry = ToolRegistry()
    @engine.registry.tool
    def read_file(path: str) -> str:
        candidate = (root / path).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("评测工具仅访问当前用例目录")
        return candidate.read_text(encoding="utf-8")
    @engine.registry.tool
    def write_file(path: str, content: str) -> dict:
        candidate = (root / path).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("评测工具仅访问当前用例目录")
        candidate.write_text(content, encoding="utf-8")
        return {"path": str(candidate), "bytes": candidate.stat().st_size}
    async def no_distillation(*args, **kwargs):
        pass
    engine._maybe_distill_conversation = no_distillation
    engine.enable_program_routing = True
    engine._build_graph()
    result = {"id": case["id"], "model": model, "runs": [], "routes": [], "recovery_ok": False, "invalidation_ok": False}
    async def execute(stage, thread_id):
        started = time.monotonic()
        response = await engine.run(thread_id, task)
        try:
            correct = json.loads(output.read_text(encoding="utf-8")) == case["expected"](source.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            correct = False
        result["runs"].append({"stage": stage, "passed": correct and not response.get("error"),
            "error": response.get("error"), "elapsed_s": round(time.monotonic() - started, 3),
            "total_tokens": response.get("total_tokens", 0), "input_tokens": response.get("input_tokens", 0),
            "steps": response.get("step_count", 0), "program": response.get("program")})
        return response
    try:
        await execute("first", case["id"])
        if not result["runs"][-1]["passed"]:
            raise ValueError("首次任务的实际产物未通过业务断言")
        saved = await engine.save_session_program(case["id"], [str(output)])
        result["program_id"] = saved["id"]
        queries = [task, "不要执行，请解释这个任务", task + " 但改为另一种格式", "Explain this report", "你好"]
        result["routes"] = [{"message": query, "expected": saved["id"] if query == task else None,
                             "actual": engine._route_program(query)} for query in queries]
        output.unlink()
        reused = await execute("reuse", case["id"] + "-reuse")
        result["runs"][-1]["passed"] &= (reused.get("program") or {}).get("status") == "verified"
        source.write_text(case["changed"], encoding="utf-8")
        changed = await execute("changed-input", case["id"] + "-changed")
        result["invalidation_ok"] = ((changed.get("program") or {}).get("status") == "invalidated"
                                     and engine._route_program(task) is None)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            result["recovery_ok"] = await recovery_case(engine, root)
        except Exception as exc:
            result["recovery_error"] = f"{type(exc).__name__}: {exc}"
        if engine._bg_tasks:
            await asyncio.gather(*list(engine._bg_tasks), return_exceptions=True)
        engine.saver.close()
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="脚本模型自检；不作为真实模型质量结果")
    parser.add_argument("--model")
    parser.add_argument("--base-url")
    parser.add_argument("--min-pass", type=float, default=0.8)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args(argv)
    if not 0 <= options.min_pass <= 1:
        parser.error("--min-pass 必须位于 0 到 1")
    from app.config import load_dotenv_env
    for key, value in load_dotenv_env().items():
        os.environ.setdefault(key, value)
    env = dict(os.environ)
    with tempfile.TemporaryDirectory(prefix="axiom-golden-") as directory:
        root = Path(directory).resolve()
        for name in ("TASK_DB", "ARTIFACTS_DB", "ARTIFACT_DB", "AUTOMATION_DB", "CHECKPOINT_DB", "LEDGER_DB",
                     "TRANSCRIPTS_DB", "MEMORY_PATH", "DURABLE_TASKS_DB", "SESSION_CHECKPOINTS_DB", "ORCHESTRATION_HISTORY_DB"):
            os.environ["SA_" + name] = str(root / (name.lower() + ".db"))
        os.environ["SA_PROGRAMS_DIR"] = str(root / "programs")
        os.environ["SA_HISTORY_DIR"] = str(root / "history")
        async def run():
            return [await run_case(case, root / case["id"], options, env) for case in fixtures()]
        results = asyncio.run(run())
        # SQLite cursors may form cycles; release them before Windows removes the isolated databases.
        gc.collect()
    # Every expected phase counts, including phases that could not start after a failure.
    for result in results:
        present = {run["stage"] for run in result["runs"]}
        result["runs"].extend({"stage": phase, "passed": False, "error": "未执行：前置阶段失败"}
                              for phase in ("first", "reuse", "changed-input") if phase not in present)
    metrics = summarize(results)
    report = {"suite": "task-lifecycle-v1", "mode": "scripted" if options.offline else "live-model",
              "models": sorted({result["model"] for result in results}),
              "created_at": datetime.now(timezone.utc).isoformat(), "metrics": metrics, "results": results}
    passed = (metrics["success_rate"] >= options.min_pass and metrics["misroute_rate"] == 0
              and metrics["recovery_success_rate"] >= options.min_pass
              and metrics["invalidation_success_rate"] >= options.min_pass
              and metrics["negative_route_cases"] == len(results) * 4)
    report["passed"] = passed
    output = options.output or ROOT / "data/eval_reports/lifecycle" / f"report_{datetime.now(timezone.utc):%Y%m%dT%H%M%S%f}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"passed": passed, "mode": report["mode"], "metrics": metrics, "report": str(output)}, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
