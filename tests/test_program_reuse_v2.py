"""Regression tests for Program Reuse Pipeline v2 optimizations."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from synapse_agent import LLMResult, SynapseState, ToolRegistry


def test_prune_auto_program_calls_strips_noise_and_keeps_primary_glob(tmp_path):
    from app.program.lifecycle import prune_auto_program_calls

    src = tmp_path / "demo_a.txt"
    out = tmp_path / "report_a2.md"
    noisy_calls = [
        {"name": "glob_files", "args": {"pattern": "demo_a.txt", "path": str(tmp_path)}, "ok": True},
        {"name": "shell", "args": {"command": "python --version"}, "ok": True},
        {"name": "read_file", "args": {"path": str(src)}, "ok": True},
        {"name": "read_file", "args": {"path": str(src)}, "ok": True},
        {"name": "code_exec", "args": {"code": f"print(len(open(r'{src}').read()))"}, "ok": True},
        {"name": "write_file", "args": {"path": str(out), "content": "summary"}, "ok": True, "outputs": [str(out)]},
        {"name": "read_file", "args": {"path": str(out)}, "ok": True},
    ]
    distilled = prune_auto_program_calls(noisy_calls, [str(out)], tmp_path)
    assert [c["name"] for c in distilled] == ["read_file", "code_exec", "write_file"]

    # When glob itself is the primary data-gathering step (no later read_file), keep it!
    glob_primary = [
        {"name": "glob", "args": {"pattern": "**/*.py", "path": str(tmp_path)}, "ok": True},
        {"name": "write_file", "args": {"path": str(out), "content": "list"}, "ok": True, "outputs": [str(out)]},
    ]
    kept = prune_auto_program_calls(glob_primary, [str(out)], tmp_path)
    assert [c["name"] for c in kept] == ["glob", "write_file"]


def test_extract_parameterizable_schema_fixes_done_template_and_exec_script_paths():
    from app.program.lifecycle import extract_parameterizable_schema

    reg = ToolRegistry()

    def read_file(path: str) -> str:
        return ""

    def code_exec(code: str, timeout: int = 30) -> str:
        return ""

    def shell(command: str, python: bool = False, timeout: int = 30) -> str:
        return ""

    def write_file(path: str, content: str) -> str:
        return ""

    reg.register(read_file, read_only=True)
    reg.register(code_exec, read_only=False)
    reg.register(shell, read_only=False)
    reg.register(write_file, read_only=False)

    nodes = [
        {"id": "step_0", "kind": "tool", "tool": "read_file", "args": {"path": r"C:\workspceai\demo_a.txt"}},
        {
            "id": "step_1",
            "kind": "tool",
            "tool": "code_exec",
            "args": {
                "code": "from pathlib import Path\np = Path(r'C:\\workspceai\\demo_a.txt')\nprint(len(p.read_text()))",
                "timeout": 30,
            },
        },
        {
            "id": "step_2",
            "kind": "tool",
            "tool": "write_file",
            "args": {"path": r"C:\workspceai\report_a2.md", "content": "行数：3\n字数：20"},
        },
        {
            "id": "done",
            "kind": "answer",
            "template": "已复用经过检查的步骤。产物：\nC:\\workspceai\\report_a2.md",
        },
    ]
    schema, param_nodes = extract_parameterizable_schema(nodes, reg)

    assert set(schema["properties"].keys()) == {"input_path", "output_path"}
    assert "code" not in schema["properties"]
    assert "timeout" not in schema["properties"]

    by_id = {n["id"]: n for n in param_nodes}
    assert "{{inputs.input_path}}" in by_id["step_1"]["args"]["code"]
    assert "demo_a.txt" not in by_id["step_1"]["args"]["code"]

    synth = by_id["synth_step_2"]
    assert synth["kind"] == "llm_call"
    assert synth["tier"] == "cheap"
    assert "{{step_0.output}}" in synth["prompt"]
    assert "{{step_1.output}}" in synth["prompt"]

    assert by_id["done"]["template"] == "已复用经过检查的步骤。产物：\n{{inputs.output_path}}"


def test_dynamic_output_verification_structural_dedup_and_auto_graduation(tmp_path, monkeypatch):
    from tests.test_program_lifecycle import build_task_engine, finish

    engine, adapter, calls, source, output = build_task_engine(tmp_path, monkeypatch)
    engine.enable_llm_program_judge = False
    other = tmp_path / "other.txt"
    other.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    other_out = tmp_path / "other_report.json"

    async def scenario():
        try:
            # 1) First run auto-captures parameterized program
            first = await engine.run("auto-v2-1", "统计 input.txt 的行数并生成 report.json 报告")
            assert not first.get("error"), first
            pid = first["auto_program"]["id"]
            assert pid not in engine._routable_programs
            assert engine._programs[pid].provenance.reuse_verified is False
            done_node = next(n for n in engine._programs[pid].nodes if n.id == "done")
            assert "{{inputs.output_path}}" in (done_node.template or "")
            assert "report.json" not in (done_node.template or "")

            # 2) A second similar session task deduplicates structurally instead of spawning a clone
            before_count = len(engine._programs)
            second_capture = await engine.run("auto-v2-2", "统计 input.txt 的行数并生成 report.json")
            assert not second_capture.get("error"), second_capture
            assert second_capture["auto_program"]["id"] == pid
            assert len(engine._programs) == before_count

            # 3) Verified parameterized reuse checks the new dynamic output file AND auto-graduates
            reused = await engine.run_program(
                pid,
                "reuse-grad",
                "统计 other.txt 并生成 other_report.json",
                arguments={"input_path": str(other), "source": str(other), "output_path": str(other_out)},
            )
            assert not reused.get("error"), reused
            assert reused["program"]["status"] == "verified", reused
            assert reused["program"].get("graduated") is True
            assert str(other_out) in reused["reply"]
            assert str(output) not in reused["reply"]
            details = reused["program"]["acceptance"]["details"]
            assert any(d.get("kind") == "parameterized_output" and d.get("ok") is True for d in details)
            assert pid in engine._routable_programs
            assert engine._programs[pid].provenance.reuse_verified is True

            # 4) Restart simulation: scan_programs_dir restores graduated program into _routable_programs
            engine._programs.clear()
            engine._routable_programs.clear()
            assert engine.scan_programs_dir() == 1
            assert pid in engine._routable_programs

            # 5) If a parameterized write tool creates an empty file, dynamic verification fails it
            def empty_write(path: str, content: str) -> str:
                Path(path).write_text("", encoding="utf-8")
                return "ok"

            engine.registry.unregister("write_file")
            engine.registry.register(empty_write, name="write_file", read_only=False)
            from app.program.schema import ProgramArtifact
            empty_prog = ProgramArtifact.model_validate({
                "id": "empty-writer",
                "input_schema": {
                    "type": "object",
                    "properties": {"output_path": {"type": "string"}},
                    "required": ["output_path"],
                },
                "nodes": [
                    {"id": "w", "kind": "tool", "tool": "write_file", "args": {"path": "{{inputs.output_path}}", "content": "x"}},
                    {"id": "done", "kind": "answer", "template": "done {{inputs.output_path}}"},
                ],
                "edges": [["w", "done"]],
                "provenance": {"compiled_by": "auto", "run_verified": True},
            })
            engine.register_program(empty_prog, persist=False)
            bad_out = tmp_path / "empty.md"
            failed = await engine.run_program(
                "empty-writer", "empty-check", "write empty",
                arguments={"output_path": str(bad_out)},
            )
            assert failed.get("error") and "产物检查未通过" in failed["error"], failed
            assert failed["program"]["status"] == "failed"
            assert "empty-writer" not in engine._routable_programs
        finally:
            await finish(engine)

    asyncio.run(scenario())


def test_parameterized_workflow_rot_tolerance_and_glob_input_tracking(tmp_path):
    from app.program.lifecycle import capture_environment, environment_change, input_paths, tool_schema_signature
    from app.program.schema import ProgramArtifact

    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    assert input_paths("glob", {"path": ".", "pattern": "*.py"}, tmp_path) == [tmp_path.resolve()]

    reg = ToolRegistry()

    def read_file(path: str) -> str:
        return "v1"

    def read_file_v2(path: str) -> str:
        return "v2 internal implementation changed"

    def read_file_breaking(filepath: str) -> str:
        return "schema changed"

    reg.register(read_file, name="read_file", read_only=True)
    env = capture_environment(reg, [{"name": "read_file", "args": {"path": "a.py"}}], tmp_path, [])
    env["tool_schemas"] = {"read_file": tool_schema_signature(reg.get("read_file"))}
    env["inputs"] = {}
    env["recursive_inputs"] = []

    param_art = ProgramArtifact.model_validate({
        "id": "param-wf",
        "input_schema": {"type": "object", "properties": {"input_path": {"type": "string"}}, "required": ["input_path"]},
        "nodes": [{"id": "s0", "kind": "tool", "tool": "read_file", "args": {"path": "{{inputs.input_path}}"}}],
        "provenance": {"compiled_by": "auto", "run_verified": True, "environment": env},
    })

    # Same schema + different implementation + different workdir => still valid!
    other_dir = tmp_path / "other_ws"
    other_dir.mkdir()
    reg.get("read_file").func = read_file_v2
    assert environment_change(param_art, reg, other_dir) is None

    # Breaking parameter schema change => detected!
    reg.unregister("read_file")
    reg.register(read_file_breaking, name="read_file", read_only=True)
    assert "参数契约已变化" in (environment_change(param_art, reg, other_dir) or "")

    # Missing tool => detected!
    reg.unregister("read_file")
    assert "已不可用" in (environment_change(param_art, reg, other_dir) or "")


def test_llm_node_places_program_directory_at_dynamic_tail(tmp_path, monkeypatch):
    from tests.test_program_lifecycle import build_task_engine, finish

    engine, adapter, _, _, _ = build_task_engine(tmp_path, monkeypatch)
    engine.enable_llm_program_judge = False
    seen_batches: list[list[dict]] = []

    async def capture_chat(messages, **kwargs):
        seen_batches.append([dict(m) for m in messages])
        return LLMResult(content="好的", model="fixture", usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})

    async def scenario():
        try:
            # First run to auto-capture a program
            await engine.run("tail-seed", "统计 input.txt 的行数并生成 report.json 报告")
            adapter.chat = capture_chat

            await engine.run("tail-1", "统计 other.txt 的行数并写入 out.md")
            await engine.run("tail-2", "今天天气怎么样")

            assert len(seen_batches) == 2
            msgs_with_prog, msgs_without_prog = seen_batches

            # Locate user message index in both turns
            u_idx_1 = next(i for i, m in enumerate(msgs_with_prog) if m.get("role") == "user")
            u_idx_2 = next(i for i, m in enumerate(msgs_without_prog) if m.get("role") == "user")

            # Static prefix BEFORE user message must be 100% identical (prompt-cache safe!)
            assert msgs_with_prog[:u_idx_1] == msgs_without_prog[:u_idx_2]

            # Program directory must appear AFTER the user message in the dynamic tail!
            tail_1 = msgs_with_prog[u_idx_1 + 1:]
            assert any("程序记忆目录" in str(m.get("content", "")) for m in tail_1)
            assert not any("程序记忆目录" in str(m.get("content", "")) for m in msgs_with_prog[:u_idx_1])
        finally:
            await finish(engine)

    asyncio.run(scenario())


def test_selection_aliases_synonyms_and_llm_call_tier_routing(monkeypatch):
    from app.program.selection import program_prompt_entry, select_program_candidates
    from app.graph_runtime.workflow_nodes import llm_call_node
    from app.services.state_schema import sp

    prog = {
        "id": "p-count",
        "version": 1,
        "routed": True,
        "capability": "读取 demo_a.txt 统计字数写入 report.md",
        "task_description": "读取 demo_a.txt 统计字数写入 report.md",
        "preconditions": [],
        "outputs": ["报告文件"],
        "side_effects": ["write_file"],
        "input_schema": {
            "type": "object",
            "properties": {
                "input_path": {"type": "string"},
                "output_path": {"type": "string"},
            },
        },
        "feedback": {"business": {"verified": 3, "failed": 0, "runs": 3, "sample_sufficient": False, "success_rate": None}},
        "performance": {"sample_sufficient": False, "avg_latency_ms": None},
    }
    selected = select_program_candidates("帮我查看源文件并计算后保存输出文件", [prog])
    assert [p["id"] for p in selected] == ["p-count"]
    entry = program_prompt_entry(selected[0])
    assert entry["verified_runs"] == 3

    # Verify llm_call_node honors tier="cheap" via model_for_tier and falls back safely
    called_models: list[str] = []

    class FakeRouter:
        async def chat(self, msgs, *, model, max_tokens=1024):
            called_models.append(model)
            return SimpleNamespace(content="synthesized", usage={"prompt_tokens": 1, "completion_tokens": 1})

    ctx = SimpleNamespace(router=FakeRouter(), _active_model=lambda: "main-heavy-model")

    monkeypatch.setenv("SA_TIER_CHEAP", "fast-cheap-model")
    st1 = SynapseState(thread_id="t1")
    sp.set(st1, "_node_cfg", {"id": "synth_1", "tier": "cheap", "prompt": "hi", "max_tokens": 128})
    asyncio.run(llm_call_node(st1, ctx))
    assert called_models[-1] == "fast-cheap-model"

    monkeypatch.delenv("SA_TIER_CHEAP", raising=False)
    monkeypatch.setattr("app.config.models.model_for_tier", lambda t: None)
    st2 = SynapseState(thread_id="t2")
    sp.set(st2, "_node_cfg", {"id": "synth_2", "tier": "cheap", "prompt": "hi", "max_tokens": 128})
    asyncio.run(llm_call_node(st2, ctx))
    assert called_models[-1] == "main-heavy-model"


def test_llm_judge_program_reuse_and_fallback():
    from app.agent_engine.services.program_executor import ProgramExecutionService
    from app.program.schema import ProgramArtifact

    art_param = ProgramArtifact.model_validate({
        "id": "task-count",
        "capability": "读取文本文件并统计行数与字数写入报告",
        "input_schema": {
            "type": "object",
            "properties": {"input_path": {"type": "string"}, "output_path": {"type": "string"}},
            "required": ["input_path", "output_path"],
        },
        "nodes": [{"id": "done", "kind": "answer", "template": "ok"}],
        "provenance": {"compiled_by": "auto", "run_verified": True},
    })

    responses: list[str] = [
        '{"reuse": true, "program_id": "task-count", "arguments": {"input_path": "demo_c.txt", "output_path": "report_c.md"}, "reason": "同类文本统计任务"}',
        '{"reuse": true, "program_id": "task-count", "arguments": {"input_path": "demo_c.txt"}, "reason": "缺少必填输出路径"}',
        '{"reuse": false, "program_id": null, "arguments": {}, "reason": "用户要求换全新风格"}',
    ]

    class FakeJudgeRouter:
        def resolve_tier(self, tier):
            return "cheap-judge"

        async def chat(self, msgs, **kwargs):
            return SimpleNamespace(content=responses.pop(0))

    fake_agent = SimpleNamespace(
        _programs={"task-count": art_param},
        _routable_programs=set(),
        router=FakeJudgeRouter(),
        enable_llm_program_judge=True,
        default_model="main",
    )
    svc = ProgramExecutionService(fake_agent)

    async def scenario():
        hit = await svc._llm_judge_program_reuse("统计 demo_c.txt 写入 report_c.md")
        assert hit is not None
        assert hit["program_id"] == "task-count"
        assert hit["arguments"] == {"input_path": "demo_c.txt", "output_path": "report_c.md"}

        # Missing required arg -> rejected safely
        missing = await svc._llm_judge_program_reuse("统计 demo_c.txt")
        assert missing is None

        # Explicit reuse=false -> fallback to main loop
        declined = await svc._llm_judge_program_reuse("换个完全不同的风格做个新网页")
        assert declined is None

    asyncio.run(scenario())


def test_hybrid_webapp_program_compile_and_flexible_reuse(tmp_path):
    from app.program.lifecycle import build_hybrid_app_program_spec, is_hybrid_program_accepted
    from app.program.schema import ProgramArtifact
    from app.agent_engine.services.program_executor import ProgramExecutionService

    sample_html = (
        "<!DOCTYPE html><html><head><title>粒子星云</title>"
        "<style>:root{--bg:#050816;--accent:#55e7ff;}</style></head>"
        "<body><canvas id='c'></canvas><script>requestAnimationFrame(()=>{})</script></body></html>"
    )
    spec = build_hybrid_app_program_spec("帮我做个粒子动画网页", [{"html": sample_html}])
    assert [n["id"] for n in spec["nodes"]] == ["generate_app", "save_app", "done"]
    assert spec["nodes"][0]["kind"] == "llm_call"
    assert spec["nodes"][1]["kind"] == "tool" and spec["nodes"][1]["tool"] == "write_file"
    assert "requirement" in spec["input_schema"]["required"]
    assert "粒子星云" in spec["nodes"][0]["system"]

    art = ProgramArtifact.model_validate({
        "id": "hybrid-webapp-demo",
        "capability": spec["capability"],
        "input_schema": spec["input_schema"],
        "nodes": spec["nodes"],
        "edges": spec["edges"],
        "outputs": spec["outputs"],
        "provenance": {"compiled_by": "auto", "run_verified": True, "reuse_verified": True},
    })
    assert is_hybrid_program_accepted(art) is True

    class FakeHybridJudgeRouter:
        def resolve_tier(self, tier):
            return "cheap-judge"

        async def chat(self, msgs, **kwargs):
            return SimpleNamespace(
                content='{"reuse": true, "program_id": "hybrid-webapp-demo", "arguments": {"requirement": "粒子动画网页，展示大模型底层原理"}, "reason": "混合图支持任意新主题网页"}'
            )

    fake_agent = SimpleNamespace(
        _programs={"hybrid-webapp-demo": art},
        _routable_programs={"hybrid-webapp-demo"},
        router=FakeHybridJudgeRouter(),
        enable_llm_program_judge=True,
        default_model="main",
    )
    svc = ProgramExecutionService(fake_agent)

    async def scenario():
        hit = await svc._llm_judge_program_reuse("帮我做个粒子动画网页，展示大模型底层原理")
        assert hit is not None
        assert hit["program_id"] == "hybrid-webapp-demo"
        assert hit["arguments"]["requirement"] == "粒子动画网页，展示大模型底层原理"
        assert hit["arguments"]["output_path"].startswith("generated-apps/app-")
        assert hit["arguments"]["output_path"].endswith(".html")

    asyncio.run(scenario())
