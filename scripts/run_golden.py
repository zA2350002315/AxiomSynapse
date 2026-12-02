"""Isolated file-task lifecycle evaluation. Default: configured live model; --offline: scripted model.

Reports include business correctness, routing negatives, checkpoint recovery and token usage.
All task files and databases live in a temporary directory, never in the running service.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import csv
import gc
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class UnsupportedCodeValidation(ValueError):
    pass


def summarize(results):
    executions = [run for result in results for run in result.get("runs", [])]
    negatives = [route for result in results for route in result.get("routes", []) if not route["expected"]]
    lifecycle = [result for result in results if result.get("id") != "transient-read"]
    recoveries = [result["recovery_ok"] for result in lifecycle]
    def rate(values):
        return sum(values) / len(values) if values else None
    return {
        "success_rate": rate([run["passed"] for run in executions]),
        "executions": len(executions),
        "unverified_executions": sum(run.get("verification_status") == "unsupported" for run in executions),
        "misroute_rate": rate([bool(route["actual"]) for route in negatives]),
        "negative_route_cases": len(negatives),
        "recovery_success_rate": rate(recoveries), "recovery_cases": len(recoveries),
        "invalidation_success_rate": rate([result["invalidation_ok"] for result in lifecycle]),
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


def extended_fixtures():
    """Additional business tasks; assertions evaluate generated artifacts independently."""
    def json_status_counts(text):
        statuses = [str(event.get("status", "")) for event in json.loads(text)["events"]]
        return {"counts": {status: statuses.count(status) for status in sorted(set(statuses))}}

    def log_level_counts(text):
        lines = text.splitlines()
        return {
            "error_count": sum(line.startswith("ERROR ") for line in lines),
            "warning_count": sum(line.startswith("WARN ") for line in lines),
        }

    def checklist_counts(text):
        lines = [line.strip() for line in text.splitlines()]
        return {
            "done": sum(line.startswith("- [x] ") for line in lines),
            "open": sum(line.startswith("- [ ] ") for line in lines),
        }

    def validate_code(text, _source):
        def unsupported():
            raise UnsupportedCodeValidation("评测器不支持该语法，无法验证代码")
        try:
            tree = ast.parse(text)
            allowed = (ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Return, ast.If,
                       ast.Compare, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq, ast.BinOp,
                       ast.Add, ast.Sub, ast.Mult, ast.Div, ast.UnaryOp, ast.USub, ast.Not, ast.Name, ast.Load,
                       ast.Raise, ast.Call,
                       ast.Constant, ast.Expr, ast.Pass)
            functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "discount"]
            if len(functions) != 1:
                return False
            function = functions[0]
            for node in tree.body:
                if node is function:
                    continue
                if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    continue
                if not (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                        and isinstance(node.test.left, ast.Name) and node.test.left.id == "__name__"
                        and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq)
                        and len(node.test.comparators) == 1 and isinstance(node.test.comparators[0], ast.Constant)
                        and node.test.comparators[0].value == "__main__" and not node.orelse):
                    unsupported()
            if (function.body and isinstance(function.body[0], ast.Expr)
                    and isinstance(function.body[0].value, ast.Constant)
                    and isinstance(function.body[0].value.value, str)):
                function.body.pop(0)
            if any(not isinstance(node, allowed) for node in ast.walk(function)):
                unsupported()
            if function.decorator_list or function.args.defaults or function.args.kw_defaults:
                unsupported()
            allowed_messages = {id(node.args[0]) for node in ast.walk(function)
                                if isinstance(node, ast.Call) and len(node.args) == 1}
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id == "ValueError"
                        and len(node.args) == 1 and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, str) and len(node.args[0].value) <= 500 and not node.keywords):
                    unsupported()
                if isinstance(node, ast.Name) and node.id not in ("price", "rate", "ValueError"):
                    unsupported()
                if isinstance(node, ast.Constant) and not (id(node) in allowed_messages and isinstance(node.value, str) and len(node.value) <= 500):
                    if type(node.value) not in (int, float) or abs(node.value) > 1000000:
                        unsupported()
            scope = {"__builtins__": {"ValueError": ValueError}}
            exec(compile(ast.Module(body=[function], type_ignores=[]), "<evaluation>", "exec"), scope)
            return all(abs(scope["discount"](price, rate) - expected) < 1e-9 for price, rate, expected in
                       [(100, 0.2, 80), (50, 0, 50), (20, 1, 0), (99, 0.5, 49.5)])
        except (SyntaxError, TypeError, ArithmeticError):
            return False
    def validate_markdown(text, source):
        rows = list(csv.DictReader(source.splitlines()))
        totals = {row["team"]: 0 for row in rows}
        for row in rows:
            totals[row["team"]] += int(row["amount"])
        parsed = {}
        for line in text.splitlines():
            match = re.fullmatch(r"\s*\|\s*(A|B|总计)\s*\|\s*(\d+)\s*\|\s*", line)
            if match:
                if match[1] in parsed:
                    return False
                parsed[match[1]] = int(match[2])
        return parsed == {**totals, "总计": sum(totals.values())}
    return [
        {"id": "code-discount", "filename": "discount.py", "output": "fixed.py",
         "content": "def discount(price, rate):\n    return price * rate\n", "changed": "def discount(price, rate):\n    return price + rate\n",
         "instruction": "修复 discount(price, rate)：rate 是折扣比例，返回折扣后的价格，例如 100 和 0.2 返回 80。输出完整可运行 Python 源码，不要 Markdown 包裹",
         "sample": "def discount(price, rate):\n    return price * (1 - rate)\n", "validate": validate_code},
        {"id": "sales-markdown", "filename": "sales.csv", "output": "report.md",
         "content": "team,amount\nA,120\nB,70\nA,30\n", "changed": "team,amount\nA,120\nB,70\nA,30\nB,40\n",
         "instruction": "按 team 汇总 amount，生成 Markdown 报告；用两列表格，行格式为 | A | 数值 |、| B | 数值 | 和 | 总计 | 数值 |",
         "sample": lambda source: "# 销售汇总\n| 团队 | 合计 |\n| --- | --- |\n" + "\n".join(f"| {team} | {sum(int(r['amount']) for r in csv.DictReader(source.splitlines()) if r['team'] == team)} |" for team in sorted({r['team'] for r in csv.DictReader(source.splitlines())})) + f"\n| 总计 | {sum(int(r['amount']) for r in csv.DictReader(source.splitlines()))} |\n", "validate": validate_markdown},
        {"id": "json-status-count", "filename": "events.json",
         "content": '{"events":[{"status":"ok"},{"status":"error"},{"status":"ok"}]}',
         "changed": '{"events":[{"status":"ok"},{"status":"error"},{"status":"ok"},{"status":"retry"}]}',
         "instruction": "统计 events.json 中各 status 的数量，按 status 升序生成 JSON，格式为 {\"counts\":{\"error\":1,\"ok\":2}}",
         "expected": json_status_counts,
         "sample": lambda source: json.dumps(json_status_counts(source), ensure_ascii=False)},
        {"id": "log-level-count", "filename": "server.log",
         "content": "INFO server started\nWARN queue slow\nERROR timeout\nERROR retry failed\n",
         "changed": "INFO server started\nWARN queue slow\nERROR timeout\nERROR retry failed\nWARN cache miss\n",
         "instruction": "统计日志中的 ERROR 和 WARN 行数，生成 JSON，格式为 {\"error_count\":数字,\"warning_count\":数字}",
         "expected": log_level_counts,
         "sample": lambda source: json.dumps(log_level_counts(source), ensure_ascii=False)},
        {"id": "markdown-checklist", "filename": "release.md",
         "content": "# Release\n- [x] tests\n- [ ] docs\n- [ ] package\n",
         "changed": "# Release\n- [x] tests\n- [x] docs\n- [ ] package\n",
         "instruction": "统计 Markdown 清单中已完成和未完成项目数，生成 JSON，格式为 {\"done\":数字,\"open\":数字}",
         "expected": checklist_counts,
         "sample": lambda source: json.dumps(checklist_counts(source), ensure_ascii=False)},
        {"id": "transient-read", "filename": "input.txt", "output": "report.json", "fail_first_read": True,
         "content": "alpha\nbeta\n", "changed": "alpha\nbeta\ngamma\n",
         "instruction": "统计输入文件的非空行数，生成 JSON，格式为 {\"count\":数字}；如工具临时故障请恢复后完成",
         "expected": lambda text: {"count": len([line for line in text.splitlines() if line.strip()])}},
    ]


def format_demo(result):
    runs = {run["stage"]: run for run in result.get("runs", [])}
    first = runs.get("first", {})
    reuse = runs.get("reuse", {})
    changed = runs.get("changed-input", {})
    program_status = lambda run: (run.get("program") or {}).get("status", "未记录")
    routes = [route for route in result.get("routes", []) if route["expected"] is None]
    safe_routes = sum(route["actual"] is None for route in routes)
    passed = lambda run: "通过" if run.get("passed") else "失败"
    return "\n".join([
        "AxiomSynapse 程序复用演示（离线脚本模型）",
        f"首次执行：{passed(first)}，{first.get('steps', 0)} 步",
        f"重复任务：{passed(reuse)}，程序状态 {program_status(reuse)}",
        f"输入变化：{passed(changed)}，程序状态 {program_status(changed)}",
        f"误路由反例：{safe_routes}/{len(routes)} 未触发程序",
        f"检查点恢复：{'通过' if result.get('recovery_ok') else '失败'}",
        "离线结果仅验证执行流程，不代表真实模型质量、延迟或 Token 成本。",
    ])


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
    source, output = root / case["filename"], root / case.get("output", "report.json")
    source.write_text(case["content"], encoding="utf-8")
    task = f"读取 {source}。{case['instruction']}。使用 write_file 写入 {output}。请实际执行并交付文件。"

    class ScriptedModel(BaseLLMAdapter):
        model = "scripted-golden"
        calls = 0
        async def chat(self, messages, **kwargs):
            step = self.calls % (4 if case.get("fail_first_read") else 3)
            self.calls += 1
            if case.get("fail_first_read"):
                step = 0 if step == 1 else max(0, step - 1)
            usage = {"prompt_tokens": 87, "completion_tokens": 32, "total_tokens": 119}
            if step == 2:
                return LLMResult(content="已生成实际报告，请检查文件。", model=self.model, usage=usage)
            name, args = (("read_file", {"path": str(source)}) if step == 0 else
                          ("write_file", {"path": str(output), "content": (case["sample"](source.read_text(encoding="utf-8")) if callable(case.get("sample")) else case["sample"]) if "sample" in case else json.dumps(case["expected"](source.read_text(encoding="utf-8")), ensure_ascii=False)}))
            return LLMResult(content="", model=self.model, tool_calls=[{"id": f"call-{self.calls}",
                "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}],
                usage=usage)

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
    read_attempts = 0
    def read_file(path: str) -> str:
        """读取评测输入文件。"""
        nonlocal read_attempts
        read_attempts += 1
        if case.get("fail_first_read") and read_attempts == 1:
            raise ConnectionError("临时读取故障，请重试")
        candidate = (root / path).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("评测工具仅访问当前用例目录")
        if options.production_tools:
            from app.tools_builtin.code import read_file as production_read_file
            return production_read_file(str(candidate))
        return candidate.read_text(encoding="utf-8")
    engine.registry.register(read_file, read_only=True)
    @engine.registry.tool
    def write_file(path: str, content: str) -> str | dict:
        candidate = (root / path).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("评测工具仅访问当前用例目录")
        if options.production_tools:
            from app.tools_builtin.code import write_file as production_write_file
            return production_write_file(str(candidate), content)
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
        validation_error = None
        try:
            actual = output.read_text(encoding="utf-8")
            source_text = source.read_text(encoding="utf-8")
            correct = case["validate"](actual, source_text) if "validate" in case else json.loads(actual) == case["expected"](source_text)
        except UnsupportedCodeValidation as exc:
            correct = False
            validation_error = str(exc)
        except (OSError, ValueError):
            correct = False
        result["runs"].append({"stage": stage, "passed": correct and not response.get("error"),
            "error": response.get("error") or validation_error, "elapsed_s": round(time.monotonic() - started, 3),
            "verification_status": "unsupported" if validation_error else ("passed" if correct else "failed"),
            "total_tokens": response.get("total_tokens", 0), "input_tokens": response.get("input_tokens", 0),
            "steps": response.get("step_count", 0), "program": response.get("program"),
            "failed_artifact": actual[:4000] if not correct and 'actual' in locals() else None})
        return response
    try:
        await execute("first", case["id"])
        if case.get("fail_first_read"):
            result["model_recovery_ok"] = result["runs"][-1]["passed"] and read_attempts >= 2
        if not result["runs"][-1]["passed"]:
            raise ValueError(result["runs"][-1]["error"] or "首次任务的实际产物未通过业务断言")
        if case.get("fail_first_read"):
            return result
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
    parser.add_argument("--extended", action="store_true", help="包含代码修复、Markdown 报告及真实模型临时故障恢复")
    parser.add_argument("--production-tools", action="store_true", help="使用受限目录中的内建文件读写实现")
    parser.add_argument("--case", action="append", help="只运行指定用例，可重复指定")
    parser.add_argument("--offline", action="store_true", help="脚本模型自检；不作为真实模型质量结果")
    parser.add_argument("--demo", action="store_true", help="运行单个离线程序复用演示")
    parser.add_argument("--model")
    parser.add_argument("--base-url")
    parser.add_argument("--min-pass", type=float, default=0.8)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args(argv)
    if not 0 <= options.min_pass <= 1:
        parser.error("--min-pass 必须位于 0 到 1")
    selected = fixtures() + extended_fixtures() if options.extended else fixtures()
    if options.demo:
        if options.extended or options.production_tools or options.case or options.model or options.base_url:
            parser.error("--demo 不能与扩展用例、真实模型或工具选项同时使用")
        options.offline = True
        options.min_pass = 1
        selected = [case for case in fixtures() if case["id"] == "line-count"]
    if options.case:
        unknown = set(options.case) - {case["id"] for case in selected}
        if unknown:
            parser.error("未知用例: " + ", ".join(sorted(unknown)))
        selected = [case for case in selected if case["id"] in options.case]
    from app.config import load_dotenv_env
    for key, value in load_dotenv_env().items():
        os.environ.setdefault(key, value)
    env = dict(os.environ)
    if options.production_tools:
        os.environ["SA_SNAPSHOT_ENABLED"] = "0"
    with tempfile.TemporaryDirectory(prefix="axiom-golden-") as directory:
        root = Path(directory).resolve()
        for name in ("TASK_DB", "ARTIFACTS_DB", "ARTIFACT_DB", "AUTOMATION_DB", "CHECKPOINT_DB", "LEDGER_DB",
                     "TRANSCRIPTS_DB", "MEMORY_PATH", "DURABLE_TASKS_DB", "SESSION_CHECKPOINTS_DB", "ORCHESTRATION_HISTORY_DB"):
            os.environ["SA_" + name] = str(root / (name.lower() + ".db"))
        os.environ["SA_PROGRAMS_DIR"] = str(root / "programs")
        os.environ["SA_HISTORY_DIR"] = str(root / "history")
        async def run():
            return [await run_case(case, root / case["id"], options, env) for case in selected]
        results = asyncio.run(run())
        # SQLite cursors may form cycles; release them before Windows removes the isolated databases.
        gc.collect()
    # Every expected phase counts, including phases that could not start after a failure.
    for result in results:
        present = {run["stage"] for run in result["runs"]}
        phases = ("first",) if result["id"] == "transient-read" else ("first", "reuse", "changed-input")
        result["runs"].extend({"stage": phase, "passed": False, "error": "未执行：前置阶段失败"}
                              for phase in phases if phase not in present)
    metrics = summarize(results)
    fault_cases = [r for r in results if r["id"] == "transient-read"]
    metrics["model_transient_recovery_success_rate"] = (sum(bool(r.get("model_recovery_ok")) for r in fault_cases) / len(fault_cases)) if fault_cases and not options.offline else None
    metrics["model_transient_recovery_cases"] = len(fault_cases) if not options.offline else 0
    report = {"suite": "task-lifecycle-v1", "mode": "scripted" if options.offline else "live-model",
              "tools": "production-file-tools-isolated" if options.production_tools else "fixture",
              "models": sorted({result["model"] for result in results}),
              "created_at": datetime.now(timezone.utc).isoformat(), "metrics": metrics, "results": results}
    passed = (metrics["success_rate"] >= options.min_pass and metrics["misroute_rate"] in (None, 0)
              and (metrics["recovery_success_rate"] is None or metrics["recovery_success_rate"] >= options.min_pass)
              and (metrics["invalidation_success_rate"] is None or metrics["invalidation_success_rate"] >= options.min_pass)
              and metrics["negative_route_cases"] == sum(r["id"] != "transient-read" for r in results) * 4
              and (not fault_cases or options.offline or metrics["model_transient_recovery_success_rate"] == 1))
    report["passed"] = passed
    output = options.output or ROOT / "data/eval_reports/lifecycle" / f"report_{datetime.now(timezone.utc):%Y%m%dT%H%M%S%f}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if options.demo:
        print(format_demo(results[0]))
        print(f"详细报告：{output}")
    else:
        print(json.dumps({"passed": passed, "mode": report["mode"], "metrics": metrics, "report": str(output)}, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
