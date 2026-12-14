"""M3 核心原语与按会话按需加载回归测试。"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from app.agent_engine import ToolAgent
from app.graph_runtime.context import NodeContext
from app.graph_runtime.nodes.routing import requires_approval
from app.tools_builtin.code import edit_file, glob, grep, read_file, write_file
from app.tools_builtin.shell import shell
from synapse_agent import BaseLLMAdapter, LLMResult


class _ScriptedAdapter(BaseLLMAdapter):
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def chat(self, messages, tools=None, **kwargs):
        self.calls.append({"messages": list(messages), "tools": list(tools or [])})
        if self.responses:
            nxt = self.responses.pop(0)
            if callable(nxt):
                return await nxt(messages, tools)
            return nxt
        return LLMResult(content="done", model="test")


def _make_agent(tmp_path: Path, adapter=None, hitl_mode: str = "default") -> ToolAgent:
    return ToolAgent(
        api_key="test",
        echo=False,
        llm_adapter=adapter or _ScriptedAdapter([]),
        memory_path=str(tmp_path / "memory.db"),
        checkpoint_path=str(tmp_path / "checkpoint.db"),
        hitl_mode=hitl_mode,
        enable_planning=False,
        enable_verification=False,
    )


def test_default_tool_surface_under_15_and_legacy_aliases_callable(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    agent = _make_agent(tmp_path)
    tools = agent._build_tools("t-default")
    names = [t["function"]["name"] for t in tools]
    assert len(names) <= 15, f"默认工具数超过 15：{len(names)} -> {names}"
    assert {"read_file", "edit_file", "write_file", "delete_file", "move_file",
            "grep", "glob", "shell", "web_fetch", "web_search",
            "subagent", "remember", "recall", "program_call", "activate_tools"} == set(names)
    # 历史兼容别名不暴露给模型，但 registry 仍可确定性调用
    for legacy in ("read_file_lines", "grep_code", "glob_files", "powershell", "code_exec"):
        assert legacy not in names
        assert agent.registry.get(legacy) is not None
    sample = tmp_path / "hello.txt"
    sample.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    r1 = asyncio.run(agent.registry.acall_with("read_file_lines", {"path": "hello.txt", "offset": 2, "limit": 1}))
    assert r1.ok and "beta" in str(r1.result)
    r2 = asyncio.run(agent.registry.acall_with("grep_code", {"pattern": "beta", "path": "."}))
    assert r2.ok and "beta" in str(r2.result)


def test_workdir_unification_and_workspace_grep(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    ws.mkdir()
    monkeypatch.setenv("SA_WORKDIR", str(ws))
    w_res = write_file("sub/demo.py", "def add(a, b):\n    return a + b\n")
    assert "[write_file] 已写入" in w_res
    assert "语法警告" not in w_res
    assert (ws / "sub" / "demo.py").is_file()

    # read_file 相对路径与行号范围读取
    assert "def add(a, b):" in read_file("sub/demo.py")
    sliced = read_file("sub/demo.py", start_line=2, end_line=2)
    assert "2|     return a + b" in sliced

    # grep 能够在名为 workspace/ 的目录内检索到命中（已修复 --glob !workspace/** Bug）
    g_res = grep("return a \\+ b", path=".", files_only=False)
    assert "return a + b" in g_res and "无命中" not in g_res
    g_files = grep("def add", path=".", files_only=True)
    assert "demo.py" in g_files

    # glob 相对路径基于工作区
    gl = glob("**/*.py", path=".")
    assert "demo.py" in gl


def test_atomic_multi_edit_rollback_and_syntax_feedback(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    py_file = tmp_path / "calc.py"
    py_file.write_text("x = 1\ny = 2\nz = x + y\n", encoding="utf-8")

    # 1. 多块编辑中第 2 块失败 -> 整批原子回滚，文件一字未改
    fail_res = edit_file(
        "calc.py",
        edits=[
            {"old_text": "x = 1", "new_text": "x = 10"},
            {"old_text": "nonexistent_line", "new_text": "broken"},
        ],
    )
    assert "未写入任何更改" in fail_res
    assert py_file.read_text(encoding="utf-8") == "x = 1\ny = 2\nz = x + y\n"

    # 2. 多块编辑全部命中 -> 原子写入 + unified diff
    ok_res = edit_file(
        "calc.py",
        edits=[
            {"old_text": "x = 1", "new_text": "x = 10"},
            {"old_text": "y = 2", "new_text": "y = 20"},
        ],
    )
    assert "已原子应用 2 处编辑" in ok_res
    assert "-x = 1" in ok_res and "+x = 10" in ok_res
    assert "语法警告" not in ok_res

    # 3. 写入非法 .py / .json 语法 -> 自动返回语法警告
    bad_py = edit_file("calc.py", old_text="z = x + y", new_text="z = (x + y")
    assert "[语法警告 .py]" in bad_py
    bad_json = write_file("cfg.json", '{"a": 1,}')
    assert "[语法警告 .json]" in bad_json


def test_shell_workdir_python_and_offload(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    # Python 沙箱模式
    py_out = shell("print(6 * 7)", python=True)
    assert "exit=0" in py_out and "42" in py_out

    # 超 8KB 输出自动落盘并给出 read_file 指针
    big_out = shell("for i in range(600): print(f'line_{i:04d}_' + 'x' * 20)", python=True)
    assert "已落盘至" in big_out and "read_file(" in big_out
    offload_files = list((tmp_path / "tool_outputs").glob("shell_*.log"))
    assert len(offload_files) == 1


def test_activate_tools_is_per_thread_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    adapter = _ScriptedAdapter([
        LLMResult(
            content="",
            model="test",
            tool_calls=[{
                "id": "c1",
                "type": "function",
                "function": {"name": "activate_tools", "arguments": '{"group": "image"}'},
            }],
        ),
        LLMResult(content="已解锁生图工具", model="test"),
    ])
    agent = _make_agent(tmp_path, adapter=adapter)
    agent._build_graph()

    assert "image_gen" not in {t["function"]["name"] for t in agent._build_tools("thread-A")}
    assert "image_gen" not in {t["function"]["name"] for t in agent._build_tools("thread-B")}

    res = asyncio.run(agent.run("thread-A", "我要生图"))
    assert res.get("reply") == "已解锁生图工具"

    # thread-A 看到 image_gen；thread-B 与全局 active_groups 完全不受污染！
    assert "image_gen" in {t["function"]["name"] for t in agent._build_tools("thread-A")}
    assert "image_gen" not in {t["function"]["name"] for t in agent._build_tools("thread-B")}
    assert "image" not in (agent.active_groups or set())


def test_zero_mcp_startup_succeeds_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    monkeypatch.setattr("app.agent_engine.run_mixin.build_adapters", lambda env, which="all": [])
    agent = _make_agent(tmp_path)
    tools = asyncio.run(agent.start())
    assert agent._started is True
    assert "read_file" in tools and "shell" in tools and "subagent" in tools


def test_subagent_hitl_gating_and_concurrency_semantics(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    agent = _make_agent(tmp_path, hitl_mode="default")
    ctx = NodeContext.from_agent(agent)

    # 1. HITL 门控：纯 readonly 不需要审批；包含 write 时父层一次性审批
    ro_call = {"action": "subagent", "args": {"tasks": [{"role": "r1", "prompt": "check", "mode": "readonly"}]}}
    wr_call = {"action": "subagent", "args": {"tasks": [
        {"role": "r1", "prompt": "check", "mode": "readonly"},
        {"role": "w1", "prompt": "edit", "mode": "write"},
    ]}}
    assert requires_approval(ro_call, ctx, set()) is False
    assert requires_approval(wr_call, ctx, set()) is True

    # 2. readonly 并发 + write 串行执行验证
    active_ro = 0
    peak_ro = 0
    write_order = []

    async def fake_chat(messages, tools=None):
        nonlocal active_ro, peak_ro
        text = next((str(m.get("content") or "") for m in reversed(messages) if m.get("role") == "user"), "")
        if "模式: readonly" in text:
            active_ro += 1
            peak_ro = max(peak_ro, active_ro)
            await asyncio.sleep(0.08)
            active_ro -= 1
            return LLMResult(content="ro-ok", model="test")
        write_order.append(("start", text.splitlines()[0]))
        await asyncio.sleep(0.05)
        write_order.append(("end", text.splitlines()[0]))
        return LLMResult(content="write-ok", model="test")

    agent2 = _make_agent(tmp_path, adapter=_ScriptedAdapter([fake_chat, fake_chat, fake_chat, fake_chat]), hitl_mode="full")
    agent2._build_graph()
    out = asyncio.run(agent2.registry.acall_with("subagent", {
        "tasks": [
            {"role": "a", "prompt": "scan A", "mode": "readonly"},
            {"role": "b", "prompt": "scan B", "mode": "readonly"},
            {"role": "w1", "prompt": "write 1", "mode": "write"},
            {"role": "w2", "prompt": "write 2", "mode": "write"},
        ],
    }))
    assert out.ok, out.error
    data = json.loads(out.result)
    assert len(data["results"]) == 4
    assert all(r["ok"] for r in data["results"])
    assert peak_ro >= 2, f"readonly 子任务应当并发执行，实际峰值={peak_ro}"
    # write 任务严格串行：w1 start -> w1 end -> w2 start -> w2 end
    assert [ev[0] for ev in write_order] == ["start", "end", "start", "end"]
