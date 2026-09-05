"""2026-09-05 审查修复回归（P0×3 + P1×4 + P2 部分）：

- P0-1  last_usage 残留双记：ledger._on_end 与 _wrap_program_node 改 emit-once
        （值对象引用未变 → 本节点无新产出，token 记 0 / 不累加）。禁止 pop
        （路由在 end 钩子之后读 last_tool_call，pop 会静默旁路 verify 门）。
- P0-2  recompile 绕过验收门：自愈重编译走 register_program 正门（重跑 accept），
        且新工件 id 强制归属原 pid（防双键 + 旧资格残留）。
- P0-3  recompile 显式透传会话模型（不再 model=None 落引擎默认）。
- P1-4  启动扫描 programs/ 目录注册（scan_programs_dir）。
- P1-5  {"type":"program"} 永真占位：schema 编译期拒绝 + evaluate_condition 兜底失败。
- P1-6  list_programs 输出 task_description（前端基线不再硬编码「记忆体检」）。
- P1-7  restore_session 剥离 _program_* 瞬态键 + _run_impl 每轮清 _program_id。
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest

from app.ledger import GraphLedger
from app.program.schema import (
    Acceptance, Budget, NodeSpec, ProgramArtifact, Provenance,
    evaluate_condition,
)
from app.program.runner import ProgramRunner


def _usage(prompt=100, comp=50):
    return {"prompt_tokens": prompt, "completion_tokens": comp,
            "total_tokens": prompt + comp}


def _state(tid="t1"):
    st = SimpleNamespace(
        thread_id=tid,
        scratchpad={},
        meta={},
        error=None,
        step_count=1,
    )
    return st


def _mk_artifact(pid="p1", with_verify_cond="ok"):
    nodes = [
        NodeSpec(id="n1", kind="llm", tier="strong", prompt="x"),
        NodeSpec(id="n2", kind="tool", tool="filesystem_write", args={}),
    ]
    if with_verify_cond:
        nodes.append(NodeSpec(id="chk", kind="verify", condition=with_verify_cond))
    return ProgramArtifact(
        id=pid, version=1,
        nodes=nodes,
        edges=[["n1", "n2"]],
        acceptance=Acceptance(tests=[], pass_n=1),
        provenance=Provenance(compiled_by="manual"),
    )


# ---------- P0-1：ledger 双记（emit-once）----------

def test_ledger_usage_not_double_counted_across_nodes(tmp_path):
    """llm 节点写 usage 后，后续 tool/final 节点 end 不得再记同一 usage。"""
    db = str(tmp_path / "ledger.db")
    led = GraphLedger(db_path=db)
    led._init_db()

    async def _run():
        # 模拟一次 llm 节点 end（usage 新写）→ 应记
        s1 = _state()
        s1.scratchpad["last_usage"] = _usage(100, 50)  # total 150
        await led._on_end("llm_node", s1)
        # 后续 tool 节点 end：同一 usage 残留但未变 → 不得重复记（token 记 0）
        s2 = _state()
        s2.scratchpad["last_usage"] = s1.scratchpad["last_usage"]  # 同对象
        await led._on_end("tool_node", s2)
        # 再一次 llm：新 usage → 记
        s3 = _state()
        s3.scratchpad["last_usage"] = _usage(10, 5)  # total 15，新对象
        await led._on_end("llm_node", s3)

    asyncio.run(_run())
    rows = led.query(limit=100)
    # llm 节点行 total=150 与 15；tool 节点行不得带 150
    by_node = {r["node"]: r["total_tokens"] for r in rows}
    assert by_node.get("llm_node") == 150 or any(
        r["node"] == "llm_node" and r["total_tokens"] == 150 for r in rows)
    # 汇总：只应计两笔 llm（150 + 15），tool 残留不得重复
    tot = sum(r["total_tokens"] for r in rows)
    assert tot == 165, f"expected 150+15=165, got {tot}"


def test_ledger_tool_attribution_not_leaked_to_llm_row(tmp_path):
    """tool 调用信息只记在 tool 节点行，后续 llm 节点行不得带旧 tool。"""
    db = str(tmp_path / "ledger2.db")
    led = GraphLedger(db_path=db)
    led._init_db()

    async def _run():
        s1 = _state()
        s1.scratchpad["last_tool_call"] = {"name": "fs_write", "ok": True}
        await led._on_end("tool_node", s1)
        s2 = _state()
        s2.scratchpad["last_tool_call"] = s1.scratchpad["last_tool_call"]
        s2.scratchpad["last_usage"] = _usage(1, 1)
        await led._on_end("llm_node", s2)

    asyncio.run(_run())
    rows = led.query(limit=100)
    tool_row = next(r for r in rows if r["node"] == "tool_node")
    llm_row = next(r for r in rows if r["node"] == "llm_node")
    assert tool_row["tool_name"] == "fs_write"
    assert llm_row["tool_name"] is None  # 不泄漏


def test_program_node_wrap_token_accumulate_once():
    """程序 llm 节点后跟 tool 节点：_program_tokens 只累加新写的 usage。"""
    from app.graph_runtime import _wrap_program_node

    calls = {"n": 0}

    async def llm_handler(state):
        calls["n"] += 1
        state.scratchpad["last_usage"] = _usage(200, 100)  # 新对象
        return state

    async def tool_handler(state):
        # tool 节点不写 last_usage（残留上一 llm 的对象）
        return state

    async def _run():
        st = _state()
        st.scratchpad["_program_budget"] = {"max_tokens": 100000}
        w_llm = _wrap_program_node(llm_handler, {"id": "L"})
        await w_llm(st)
        assert st.scratchpad["_program_tokens"] == 300, st.scratchpad["_program_tokens"]
        w_tool = _wrap_program_node(tool_handler, {"id": "T"})
        await w_tool(st)
        # tool 节点不应重复累加残留的 300
        assert st.scratchpad["_program_tokens"] == 300, \
            f"tool 节点重复累加: {st.scratchpad['_program_tokens']}"

    asyncio.run(_run())


# ---------- P0-2：recompile 重过验收门 ----------

def _agent_stub(require_acceptance=True):
    ag = SimpleNamespace(
        _programs={},
        _routable_programs=set(),
        _require_program_acceptance=require_acceptance,
    )
    return ag


def test_recompile_reruns_acceptance_gate(tmp_path, monkeypatch):
    """recompile 后未过验收的新工件必须从路由池剔除（侧门关闭）。

    走真实 register_program 验收路径：fail 测试文件 → accept 不过 → discard。
    """
    from app.agent_engine import ToolAgent

    fail_test = tmp_path / "fail.py"
    fail_test.write_text("import sys; sys.exit(1)\n", encoding="utf-8")

    old = _mk_artifact("p1")
    old.provenance = Provenance(compiled_by="llm", source_task="task x")
    old.acceptance = Acceptance(tests=["tests/acceptance/nonexistent_ok.py"], pass_n=1)

    agent = object.__new__(ToolAgent)
    agent._programs = {"p1": old}
    agent._routable_programs = {"p1"}  # 旧版曾过验收
    agent._require_program_acceptance = True
    agent.registry = MagicMock()
    agent.registry.list_tools.return_value = []

    new_art = _mk_artifact("p1")
    new_art.provenance = Provenance(compiled_by="llm", source_task="task x")
    new_art.acceptance = Acceptance(tests=[str(fail_test)], pass_n=1)

    async def fake_produce(self, task, **kw):
        return new_art.model_dump()

    with patch.object(ToolAgent, "produce_program", fake_produce):
        async def _run():
            return await agent._recompile_program("p1", "task x")

        asyncio.run(_run())

    assert agent._programs["p1"].id == "p1"      # 原地覆盖
    assert "p1" not in agent._routable_programs   # 未过验收 → 剔除


def test_recompile_forced_id_prevents_dup_key():
    """模型输出新 id 时强制归属原 pid，防 _programs 双键。"""
    from app.agent_engine import ToolAgent

    old = _mk_artifact("p1")
    old.provenance = Provenance(compiled_by="llm", source_task="task x")

    agent = object.__new__(ToolAgent)
    agent._programs = {"p1": old}
    agent._routable_programs = {"p1"}
    agent._require_program_acceptance = False  # 关闭验收简化断言
    agent.registry = MagicMock()
    agent.registry.list_tools.return_value = []

    drifted = _mk_artifact("p1-rewritten-by-llm")  # id 漂移
    drifted.provenance = Provenance(compiled_by="llm", source_task="task x")

    async def fake_produce(self, task, **kw):
        return drifted.model_dump()

    with patch.object(ToolAgent, "produce_program", fake_produce):
        async def _run():
            return await agent._recompile_program("p1", "task x")

        asyncio.run(_run())

    assert "p1" in agent._programs
    assert "p1-rewritten-by-llm" not in agent._programs  # 无双键
    assert agent._programs["p1"].id == "p1"


# ---------- P0-3：recompile 透传模型 ----------

def test_recompile_passes_model_through(monkeypatch):
    """_exec_program → _recompile_program 必须透传会话模型（不落引擎默认）。

    源码断言：_exec_program 内两处 _recompile_program 调用（腐烂自愈 / 运行失败
    重编译）都必须带 model=model——此前缺省 None 会让重编译用的模型与触发它的
    会话不一致（回落引擎默认）。防未来重构回退。
    """
    from app.agent_engine import ToolAgent
    import inspect

    src = inspect.getsource(ToolAgent._exec_program)
    # 找两处 "_recompile_program(" 调用块
    import re
    blocks = []
    for m in re.finditer(r"await self\._recompile_program\(.*?\)", src, re.S):
        blocks.append(m.group(0))
    assert len(blocks) == 2, f"期望 2 处 recompile 调用，实际 {len(blocks)}"
    for b in blocks:
        assert "model=model" in b, f"recompile 调用未透传 model: {b[:120]}"
    # 且不能是 model=None
    for b in blocks:
        assert "model=None" not in b


# ---------- P1-4：启动扫描 programs/ ----------

def test_scan_programs_dir_registers(tmp_path, monkeypatch):
    from app.agent_engine import ToolAgent
    import json

    art = _mk_artifact("scan-me")
    (tmp_path / "scan-me.json").write_text(
        art.model_dump_json(indent=2), encoding="utf-8")
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")

    agent = object.__new__(ToolAgent)
    agent._programs = {}
    agent._routable_programs = set()
    agent._require_program_acceptance = False

    n = agent.scan_programs_dir(str(tmp_path))
    assert n == 1                      # 坏文件跳过，不影响计数与其余注册
    assert "scan-me" in agent._programs
    assert "scan-me" in agent._routable_programs


def test_scan_programs_dir_missing_dir_is_noop():
    from app.agent_engine import ToolAgent

    agent = object.__new__(ToolAgent)
    agent._programs = {}
    agent._routable_programs = set()
    n = agent.scan_programs_dir("/nonexistent/programs/xyz")
    assert n == 0


# ---------- P1-5：program 契约永真占位关闭 ----------

def test_schema_rejects_program_condition():
    with pytest.raises(Exception):
        NodeSpec(id="v", kind="verify",
                 condition='{"type":"program"}')


def test_evaluate_program_condition_now_fails_closed():
    ok, reason = evaluate_condition('{"type":"program"}', "whatever")
    assert ok is False
    assert "program" in (reason or "")


def test_non_empty_condition_still_works():
    ok, _ = evaluate_condition('{"type":"non_empty"}', "x")
    assert ok is True


# ---------- P1-6：task_description 输出 ----------

def test_list_programs_includes_task_description():
    from app.agent_engine import ToolAgent

    art = _mk_artifact("p-task")
    art.task = {"description": "每日记忆体检并汇报", "intent": "体检"}
    art.provenance = Provenance(compiled_by="llm", source_task="原始完整指令")

    agent = object.__new__(ToolAgent)
    agent._programs = {"p-task": art}
    agent._routable_programs = set()

    out = agent.list_programs()
    assert out[0]["task_description"] == "每日记忆体检并汇报"


def test_list_programs_task_description_falls_back_to_source():
    from app.agent_engine import ToolAgent

    art = _mk_artifact("p-fb")
    art.task = {}  # 无 description
    art.provenance = Provenance(compiled_by="llm", source_task="作者化原话指令")

    agent = object.__new__(ToolAgent)
    agent._programs = {"p-fb": art}
    agent._routable_programs = set()

    out = agent.list_programs()
    assert out[0]["task_description"] == "作者化原话指令"


# ---------- P1-7：restore 剥离 _program_* ----------

def test_restore_session_strips_program_keys(tmp_path, monkeypatch):
    from app import session_io
    from synapse_agent import SynapseState

    class FakeSaver:
        def __init__(self, snap):
            self._snap = snap

        async def load(self, tid):
            return self._snap

    agent = SimpleNamespace(
        sessions={},
        max_steps=50,
        saver=None,
    )
    snap = SynapseState(
        thread_id="t-revive",
        messages=[{"role": "user", "content": "hi"}],
        max_steps=50,
    )
    snap.scratchpad["_program_id"] = "old-prog"
    snap.scratchpad["_program_tokens"] = 12345
    snap.scratchpad["_interrupt"] = {"pending": True}  # 审批挂起键应保留

    agent.saver = FakeSaver(snap)

    async def _run():
        st = await session_io.restore_session(agent, "t-revive")
        return st

    st = asyncio.run(_run())
    assert "_program_id" not in st.scratchpad
    assert "_program_tokens" not in st.scratchpad
    assert "_interrupt" in st.scratchpad  # 挂起键不剥离（resume 依赖）


def test_run_impl_clears_program_id_between_turns():
    """普通 loop 轮（非程序运行）必须清掉残留 _program_id，防 ledger 误归因。"""
    from app.agent_engine import ToolAgent

    agent = object.__new__(ToolAgent)
    agent.sessions = {}

    class FakeState:
        def __init__(self):
            self.scratchpad = {"_program_id": "stale", "total_tokens": 5}
            self.step_count = 9

    # 直接验证 _run_impl 的清理列表含 _program_id（防未来重构回退）
    import inspect
    src = inspect.getsource(ToolAgent._run_impl)
    assert '"_program_id"' in src
    # 且在 turn-key 清理块内
    seg = src[src.find("for _turn_key in"):src.find("):", src.find("for _turn_key in"))]
    assert '"_program_id"' in seg
