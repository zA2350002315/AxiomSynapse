"""激活层三件单测（零 token，MagicMock 伪引擎）：

1. 路由默认开：由 real-machine 验证（env 默认 1 + 空注册表 no-op）；此处验证 rot / 重编译 / 失败判定。
2. 通用 register→run 路径接重编译回路：_exec_program 运行失败且有 source_task → 重编译自愈。
3. 程序 rot / 环境变化重验证钩子：_check_program_rot 检测工具缺失/拓扑失效；_exec_program 运行前门控。

不接真模型——router.chat / _run_impl / produce_program 均用 stub；只验证接线与闭环语义。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT))

import pytest

import app.agent_engine as _ae

from app.agent_engine import ToolAgent
from app.program.schema import ProgramArtifact


@pytest.fixture(autouse=True)
def _stub_build_graph(monkeypatch):
    """把 build_graph 替换为 no-op —— 仅限本模块内的测试。

    _exec_program 内部调用模块级 build_graph(self, spec=..., assign_global=False)
    构建局部图；本文件用伪引擎，不需要真实图构建。

    ⚠️ 必须是 **fixture 作用域**而非模块级赋值：pytest 会先 import 所有测试模块再跑
    任何一个用例，模块级 `_ae.build_graph = lambda self: None` 会泄漏到整个会话，
    使其他 45 个依赖真实图构建的用例（tool roundtrip / 敏感工具审批 / 规划 / 记忆等）
    拿到空图而失败。monkeypatch 在每个用例结束后自动还原。
    """
    monkeypatch.setattr(_ae, "build_graph", lambda self, **kw: None, raising=True)


def _bind(eng, fn):
    # 把未绑定方法绑定到伪引擎（避免实例化整个 ToolAgent）
    return fn.__get__(eng)


def _art(task: str = "写诗", source_task: str = "写诗", tool: str = None) -> ProgramArtifact:
    nodes = [{"id": "a", "kind": "llm", "prompt": "写"}]
    if tool:
        nodes.append({"id": "b", "kind": "tool", "tool": tool, "args": {}})
    return ProgramArtifact.model_validate({
        "id": "p1", "version": 1,
        "task": {"description": task, "intent": "t"},
        "budget": {"max_tokens": 0, "max_steps": 0, "deadline_s": 0},
        "nodes": nodes, "edges": [],
        "acceptance": {"tests": [], "pass_n": 1},
        "provenance": {"compiled_by": "llm", "source_task": source_task},
        "match": None,
    })


def _run(coro):
    return asyncio.run(coro)


# ---------------- 件3：_check_program_rot ----------------

def test_rot_detects_missing_tool():
    eng = SimpleNamespace()
    eng.registry = SimpleNamespace(list_tools=lambda: [SimpleNamespace(name="filesystem_write")])
    eng._check_program_rot = _bind(eng, ToolAgent._check_program_rot)
    art = _art(tool="ghost_tool")
    r = eng._check_program_rot(art)
    assert r is not None and "ghost_tool" in r


def test_rot_none_when_tools_present():
    eng = SimpleNamespace()
    eng.registry = SimpleNamespace(list_tools=lambda: [SimpleNamespace(name="filesystem_write")])
    eng._check_program_rot = _bind(eng, ToolAgent._check_program_rot)
    art = _art(tool="filesystem_write")
    assert eng._check_program_rot(art) is None


def test_rot_topology_invalid():
    eng = SimpleNamespace()
    eng.registry = SimpleNamespace(list_tools=lambda: [])
    eng._check_program_rot = _bind(eng, ToolAgent._check_program_rot)
    art = ProgramArtifact.model_validate({
        "id": "p", "nodes": [{"id": "a", "kind": "llm", "prompt": "x"}],
        "edges": [["a", "ghost"]],
        "provenance": {"compiled_by": "manual", "source_task": ""},
    })
    r = eng._check_program_rot(art)
    assert r is not None and "拓扑" in r


# ---------------- 件2：_program_run_failed ----------------

def test_run_failed_variants():
    eng = SimpleNamespace()
    eng.sessions = {"t": SimpleNamespace(error="boom")}
    eng._program_run_failed = _bind(eng, ToolAgent._program_run_failed)
    assert "boom" in eng._program_run_failed({"reply": "x"}, "t")          # state.error
    assert eng._program_run_failed({"error": "e"}, "t2") is not None       # res.error
    assert eng._program_run_failed({"pending": 1}, "t3") is not None      # hitl 挂起
    assert eng._program_run_failed({"reply": ""}, "t4") is not None        # 无产出
    eng.sessions = {}                                                       # 无 state.error → 通过
    assert eng._program_run_failed({"reply": "ok"}, "t5") is None          # 通过


def test_program_feedback_keeps_business_and_structure_evidence_separate(monkeypatch, tmp_path):
    from app.program.runner import ProgramRegistry

    monkeypatch.setenv("SA_ARTIFACT_DB", str(tmp_path / "programs.db"))
    eng = SimpleNamespace(sessions={})
    record = _bind(eng, ToolAgent._record_program_result)
    record("t1", {}, {"id": "p1", "version": 1, "status": "verified", "reused": True,
                       "acceptance": {"passed": True, "scope": "query_structure"}})
    record("t2", {}, {"id": "p1", "version": 1, "status": "failed", "reused": True})
    assert ProgramRegistry().feedback("p1", 1)["business"]["runs"] == 0
    assert ProgramRegistry().feedback("p1", 1)["structure"]["runs"] == 1

    record("t3", {}, {"id": "p1", "version": 1, "status": "verified", "reused": True,
                       "acceptance": {"passed": True, "scope": "artifacts"}})
    record("t4", {}, {"id": "p1", "version": 1, "status": "failed", "reused": True,
                       "acceptance": {"passed": False, "scope": "artifacts"}})
    feedback = ProgramRegistry().feedback("p1", 1)
    assert feedback["business"] == {
        "verified": 1, "failed": 1, "runs": 2,
        "success_rate": None, "sample_sufficient": False,
    }
    assert feedback["structure"]["verified"] == 1


def test_program_catalog_exposes_capability_and_measured_feedback(monkeypatch, tmp_path):
    from app.agent_engine.program_mixin import ProgramMixin
    from app.program.runner import ProgramRegistry

    monkeypatch.setenv("SA_ARTIFACT_DB", str(tmp_path / "programs.db"))
    art = _art(tool="filesystem_write")
    art.capability = "生成并检查报告"
    art.preconditions = ["来源数据已确定"]
    art.outputs = ["日报文件"]
    eng = SimpleNamespace(
        _programs={"p1": art}, _routable_programs={"p1"},
        registry=SimpleNamespace(get=lambda name: SimpleNamespace(read_only=False)),
        _artifact_on_disk=lambda pid: None,
    )
    registry = ProgramRegistry()
    for passed in (True, True, True, True, False):
        registry.record_feedback("p1", 1, passed=passed)

    summary = _bind(eng, ProgramMixin.list_programs)()[0]
    assert summary["capability"] == "生成并检查报告"
    assert summary["preconditions"] == ["来源数据已确定"]
    assert summary["outputs"] == ["日报文件"]
    assert summary["side_effects"] == ["filesystem_write"]
    assert summary["feedback"]["business"]["success_rate"] == 0.8


# ---------------- 件2+3：_exec_program 闭环 ----------------

def _make_exec_eng(art, *, rot_side_effect=None, run_side_effect=None, produce_stub=None):
    """构造带 stub 的伪引擎，绑定 _exec_program / _recompile_program / _program_run_failed。"""
    eng = SimpleNamespace()
    eng.graph_spec = None
    eng._in_program_run = False
    eng._program_run = None
    # _exec_program 持实例级程序锁串行化物化路径（防跨会话互相踩 graph_spec）；
    # 伪引擎须自备该锁，否则 acquire 时 AttributeError。
    eng._program_lock = asyncio.Lock()
    eng._programs = {"p1": art}
    eng._load_program_artifact = lambda pid: eng._programs.get(pid)
    eng.registry = SimpleNamespace(list_tools=lambda: [])
    eng.sessions = {}
    eng.ledger = SimpleNamespace(record_compile=lambda *a, **k: None)
    # _recompile_program 现走 register_program 正门（覆盖 _programs + 路由池管理 +
    # 重跑验收门）。本文件聚焦 _exec_program 闭环（失败→重编译→重跑），验收门细节
    # 由 test_review_20260905.py::test_recompile_reruns_acceptance_gate 覆盖，
    # 故此处用语义等价的 stub：覆盖同 id 工件即可。
    eng._routable_programs = set()

    def _register_stub(source):
        art = source if hasattr(source, "id") else __import__(
            "app.program.schema", fromlist=["ProgramArtifact"]).ProgramArtifact.model_validate(source)
        eng._programs[art.id] = art
        return art.id
    eng.register_program = _register_stub

    runs = {"n": 0}
    async def _run_impl(tid, um, model=None, app=None, program=None,
                        baseline_pid=None):
        runs["n"] += 1
        if run_side_effect is not None:
            return run_side_effect(runs["n"])
        return {"reply": "诗"} if runs["n"] > 1 else {"reply": ""}
    eng._run_impl = _run_impl
    eng._runs = runs

    recompiles = {"n": 0}
    async def _produce(task, **kw):
        recompiles["n"] += 1
        return _art(source_task=task).model_dump()
    eng.produce_program = produce_stub or _produce
    eng._recompiles = recompiles

    if rot_side_effect is not None:
        eng._check_program_rot = rot_side_effect
    else:
        eng._check_program_rot = lambda a: None

    eng._exec_program = _bind(eng, ToolAgent._exec_program)
    eng._exec_program_inner = _bind(eng, ToolAgent._exec_program_inner)
    eng._record_program_result = _bind(eng, ToolAgent._record_program_result)
    eng._recompile_program = _bind(eng, ToolAgent._recompile_program)
    eng._program_run_failed = _bind(eng, ToolAgent._program_run_failed)
    eng._verify_program_run = _bind(eng, ToolAgent._verify_program_run)
    return eng


def test_exec_recompiles_on_run_failure():
    art = _art(source_task="写诗")
    eng = _make_exec_eng(art)
    out = _run(eng._exec_program("p1", "t", "写诗"))
    assert out["reply"] == "诗"
    assert eng._runs["n"] == 2              # 跑两次（失败 + 重编译后成功）
    assert eng._recompiles["n"] == 1        # 重编译一次


def test_exec_rot_heal():
    rot_flag = {"n": 0}
    def rot(art):
        if rot_flag["n"] == 0:
            rot_flag["n"] = 1
            return "工具 ghost 已不存在"
        return None
    art = _art(source_task="写诗")
    # run 始终成功（本用例只验 rot 自愈，不验运行失败重编译）
    eng = _make_exec_eng(art, rot_side_effect=rot,
                         run_side_effect=lambda n: {"reply": "诗"})
    out = _run(eng._exec_program("p1", "t", "写诗"))
    assert out["reply"] == "诗"
    assert eng._recompiles["n"] == 1        # rot 自愈重编译一次


def test_exec_rot_no_source_returns_error():
    art = _art(source_task="")              # 无 source_task，无法自愈
    eng = _make_exec_eng(art, rot_side_effect=lambda a: "工具 ghost 已不存在")
    out = _run(eng._exec_program("p1", "t", "写诗"))
    assert "error" in out and "腐烂" in out["error"]
    assert eng._recompiles["n"] == 0        # 不应尝试重编译


def test_exec_fail_no_source_no_recompile():
    art = _art(source_task="")              # 无 source_task
    eng = _make_exec_eng(art, run_side_effect=lambda n: {"reply": ""})  # 始终失败
    out = _run(eng._exec_program("p1", "t", "写诗"))
    assert out["reply"] == ""               # 如实返回失败
    assert eng._recompiles["n"] == 0        # 无 source_task 不重编译


if __name__ == "__main__":
    import traceback
    funcs = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in funcs:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
    print(f"\n{len(funcs) - failed}/{len(funcs)} passed")
    sys.exit(1 if failed else 0)
