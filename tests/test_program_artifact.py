"""Program 工件（Agent 即编译器范式）回归测试：Stage 0 收尾验证。

覆盖：
1. validate_topology 拓扑校验（合法 / 缺 tool 报错）
2. to_graph_spec 的 handler/router 映射全部落在引擎 _HANDLERS 已知集合
3. accept() 走沙箱（run_file / run_command），去掉 shell=True：
   - 通过测试（exit 0）→ met=True
   - 失败测试（exit 1）→ met=False
   - 不存在命令 → 安全失败（rc!=0），不抛
   - 未声明 tests → met=False 且带原因
4. ProgramRegistry 状态机 register → promote → active
"""
from __future__ import annotations
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from unittest.mock import MagicMock

from app.program.schema import (
    Acceptance,
    Budget,
    NodeSpec,
    ProgramArtifact,
    Provenance,
    evaluate_condition,
)
from app.program.runner import ProgramRunner, ProgramRegistry
from app.program.router import ProgramRouter
from app.graph_runtime import (  # 包裹器 / 前驱查找 / clobber 修复单测 / 路由修复
    _wrap_program_node, _program_predecessor, _program_successor,
    _program_route_or, _verify_circuit_break, build_graph,
)
from app.infra.ledger import GraphLedger  # 摊销曲线数据来源（program_id 打标 + 真实 baseline）

# 与 graph_runtime._HANDLERS 对齐的已知 handler/router 名（避免导入重型引擎）
KNOWN = {
    "tool_node", "llm_node", "verify_node", "approval_node",
    "route_tool", "route_llm", "route_verify", "route_approval",
}


def _make_artifact(accept_tests=None):
    nodes = [
        NodeSpec(id="plan", kind="llm", tier="strong", prompt="计划"),
        NodeSpec(id="do", kind="tool", tool="filesystem_write", args={"x": 1}),
        NodeSpec(id="check", kind="verify", condition="ok"),
        NodeSpec(id="approve", kind="hitl"),
    ]
    return ProgramArtifact(
        id="demo", version=1,
        nodes=nodes,
        edges=[["plan", "do"], ["do", "check"], ["check", "approve"]],
        acceptance=Acceptance(tests=accept_tests or [], pass_n=1),
        provenance=Provenance(compiled_by="manual"),
    )


def test_validate_topology_ok():
    errs = _make_artifact().validate_topology()
    assert errs == [], errs


def test_validate_topology_tool_missing():
    a = _make_artifact()
    a.nodes[1] = NodeSpec(id="do", kind="tool")  # 缺 tool
    errs = a.validate_topology()
    assert any("tool" in e for e in errs), errs


def test_to_graph_spec_maps_handlers():
    spec = _make_artifact().to_graph_spec()
    assert spec["nodes"]
    for n in spec["nodes"]:
        assert n["handler"] in KNOWN, n["handler"]
        # 2026-09-06 修复：llm/tool 程序节点一律不挂 router——默认 loop 的
        # router 返回默认图节点名（tool_node/llm_node），在程序拓扑内必然
        # NodeNotFoundError。程序图是声明式拓扑，后继只由工件 edges 决定。
        # verify 例外：route_verify 是双模路由器（有 _program_current 走程序
        # 分支：通过→后继 / 失败→前驱 / 熔断→final_node），工件 on_fail
        # 声明（retry/abort）经它生效——否则 verify 失败也按边继续。
        if n["handler"] == "verify_node":
            assert n["router"] == "route_verify", n["router"]
        elif n["handler"] == "approval_node":
            assert n["router"] == "route_approval", n["router"]
        else:
            assert n["router"] is None, n["router"]
    ids = {n["id"] for n in spec["nodes"]}
    for e in spec["edges"]:
        assert e["from"] in ids and e["to"] in ids
    ext = spec["extensions"]
    assert "budget" in ext and "acceptance" in ext and ext["program_id"] == "demo"


def _tmp_script(code: str):
    f = tempfile.NamedTemporaryFile("w", suffix=".py", delete=False)
    f.write(code)
    f.close()
    return f.name


def test_accept_passing():
    path = _tmp_script("import sys; sys.exit(0)\n")
    try:
        r = ProgramRunner(_make_artifact(accept_tests=[path])).accept()
        assert r["met"] is True, r
        assert r["details"][0]["ok"] is True
    finally:
        os.unlink(path)


def test_accept_failing():
    path = _tmp_script("import sys; sys.exit(1)\n")
    try:
        r = ProgramRunner(_make_artifact(accept_tests=[path])).accept()
        assert r["met"] is False, r
        assert r["details"][0]["ok"] is False
    finally:
        os.unlink(path)


def test_accept_sandbox_command_no_shell():
    # 命令形式走 run_command（shlex 拆分），不存在命令安全失败而非抛
    r = ProgramRunner(
        _make_artifact(accept_tests=["this_command_should_not_exist_xyz"])
    ).accept()
    assert r["passed"] is False
    assert r["details"][0]["ok"] is False
    assert "沙箱" in r["details"][0]["output"] or r["details"][0]["returncode"] != 0


def test_accept_no_tests_declared():
    r = ProgramRunner(_make_artifact(accept_tests=[])).accept()
    assert r["met"] is False
    assert "acceptance" in (r.get("reason") or ""), r


def test_registry_state_machine():
    import tempfile
    db = os.path.join(tempfile.mkdtemp(), "reg.db")
    reg = ProgramRegistry(db_path=db)
    reg.register(_make_artifact(), status="candidate")
    assert reg.list()[0]["status"] == "candidate"
    reg.promote("demo", 1)
    assert reg.list()[0]["status"] == "active"


def test_program_capability_contract_is_backward_compatible():
    old = ProgramArtifact.model_validate({
        "id": "old", "nodes": [{"id": "n", "kind": "llm", "prompt": "old"}],
    })
    assert old.capability == ""
    assert old.preconditions == []
    assert old.outputs == []

    art = ProgramArtifact.model_validate({
        "id": "contract", "capability": "核对账本金额",
        "preconditions": ["账本日期已确定"], "outputs": ["按日汇总金额"],
        "nodes": [{"id": "n", "kind": "llm", "prompt": "check"}],
    })
    assert art.model_dump(mode="json")["capability"] == "核对账本金额"
    assert art.preconditions == ["账本日期已确定"]
    assert art.outputs == ["按日汇总金额"]


def test_registry_feedback_is_versioned_and_waits_for_five_runs(tmp_path):
    reg = ProgramRegistry(db_path=str(tmp_path / "feedback.db"))
    reg.record_feedback("demo", 1, passed=True)
    first = reg.feedback("demo", 1)["business"]
    assert first == {
        "verified": 1, "failed": 0, "runs": 1,
        "success_rate": None, "sample_sufficient": False,
    }

    reg.record_feedback("demo", 1, passed=True)
    reg.record_feedback("demo", 1, passed=True)
    reg.record_feedback("demo", 1, passed=False)
    reg.record_feedback("demo", 1, passed=False)
    assert reg.feedback("demo", 1)["business"] == {
        "verified": 3, "failed": 2, "runs": 5,
        "success_rate": 3 / 5, "sample_sufficient": True,
    }
    assert reg.feedback("demo", 2)["business"]["runs"] == 0


def test_registry_migrates_legacy_feedback_as_business_scope(tmp_path):
    import sqlite3

    db = tmp_path / "legacy-feedback.db"
    with sqlite3.connect(db) as c:
        c.execute("""CREATE TABLE program_feedback (
            id TEXT, version INT, verified INT NOT NULL DEFAULT 0,
            failed INT NOT NULL DEFAULT 0, PRIMARY KEY (id, version))""")
        c.execute("INSERT INTO program_feedback VALUES ('demo', 1, 4, 1)")

    feedback = ProgramRegistry(db_path=str(db)).feedback("demo", 1)
    assert feedback["business"] == {
        "verified": 4, "failed": 1, "runs": 5,
        "success_rate": 0.8, "sample_sufficient": True,
    }
    assert feedback["structure"]["runs"] == 0


# ============ Stage 2：verify 语义契约 ============

def test_evaluate_condition_types():
    # legacy / 空 → 不接管
    assert evaluate_condition(None, "x") == (True, None)
    assert evaluate_condition("verification", "x") == (True, None)
    # contains
    assert evaluate_condition('{"type":"contains","text":"OK"}', "result OK") == (True, None)
    ok, reason = evaluate_condition('{"type":"contains","text":"OK"}', "nope")
    assert ok is False and reason
    # regex（用 [0-9]{3} 避开 JSON 非法转义 \d）
    assert evaluate_condition('{"type":"regex","pattern":"[0-9]{3}"}', "abc123") == (True, None)
    ok, _ = evaluate_condition('{"type":"regex","pattern":"[0-9]{3}"}', "abc")
    assert ok is False
    # json_valid
    assert evaluate_condition('{"type":"json_valid"}', '{"a":1}') == (True, None)
    ok, _ = evaluate_condition('{"type":"json_valid"}', "not json")
    assert ok is False
    # schema required
    assert evaluate_condition('{"type":"schema","required":["id","name"]}', '{"id":1,"name":"x"}') == (True, None)
    ok, reason = evaluate_condition('{"type":"schema","required":["id"]}', '{"name":"x"}')
    assert ok is False and "id" in reason
    # non_empty
    assert evaluate_condition('{"type":"non_empty"}', "  hi  ") == (True, None)
    assert evaluate_condition('{"type":"non_empty"}', "   ") == (False, "产出为空")
    # program → 永真占位已废弃：schema 编译期拒绝 + 运行期 fail-closed（不放行）
    ok, reason = evaluate_condition('{"type":"program"}', "anything")
    assert ok is False and "program" in reason
    # 非 JSON 字符串 → 视为必须包含子串
    assert evaluate_condition("MUSTHAVE", "xx MUSTHAVE yy") == (True, None)
    ok, reason = evaluate_condition("MUSTHAVE", "xx")
    assert ok is False and reason  # 子串缺失 → 带原因，非 None


# ============ Stage 2：路由前置匹配 ============

def _mk_prog(pid, keywords=None, regex=None, priority=0):
    return ProgramArtifact(
        id=pid, version=1,
        nodes=[NodeSpec(id="n", kind="llm")],
        match=__import__("app.program.schema", fromlist=["ProgramMatch"]).ProgramMatch(
            keywords=keywords or [], regex=regex, priority=priority),
    )


def test_router_match_keywords():
    progs = [_mk_prog("p1", keywords=["报销"]), _mk_prog("p2", keywords=["周报"])]
    assert ProgramRouter.decide("帮我写周报", progs) == "p2"
    assert ProgramRouter.decide("报销流程怎么走", progs) == "p1"
    assert ProgramRouter.decide("今天天气", progs) is None


def test_router_match_regex_and_priority():
    progs = [
        _mk_prog("p_low", keywords=["生成"], priority=0),
        _mk_prog("p_high", regex=r"生成.*报表", priority=5),
    ]
    # 正则命中 + 高优先级 → 取 p_high
    assert ProgramRouter.decide("生成季度报表", progs) == "p_high"
    # 仅关键词命中低优先级
    assert ProgramRouter.decide("生成一张图", progs) == "p_low"


def test_router_explicit_program_directive():
    progs = [_mk_prog("p1", keywords=["x"])]
    assert ProgramRouter.decide("@program p1", progs) == "p1"
    assert ProgramRouter.decide("@program other", progs) == "other"


# ============ Stage 2：预算护栏（包裹器单测，零真实图） ============

def _fake_state(scratch=None):
    class _S:
        thread_id = "t1"
        scratchpad = scratch if scratch is not None else {}
        messages = []  # 验证熔断降级时会向 messages 追加失败原因（真实 SynapseState 同构）
    return _S()


def test_wrap_program_node_passthrough_no_budget():
    calls = []
    async def h(state):
        calls.append(1)
        state.scratchpad["last_usage"] = {"total_tokens": 100}
        return state
    state = _fake_state()
    out = _run_coro(_wrap_program_node(h, {"id": "x", "condition": "verification"})(state))
    assert out is state and calls == [1]
    # 无预算 → 不累加 token、不置 _budget_hit
    assert "_program_tokens" not in state.scratchpad
    assert "_budget_hit" not in state.scratchpad
    # node_cfg 调用后还原为 prev（此处 prev=None）
    assert state.scratchpad.get("_node_cfg") is None


def test_wrap_program_node_injects_and_restores_node_cfg():
    seen = {}
    async def h(state):
        seen["cfg"] = state.scratchpad.get("_node_cfg")
        return state
    state = _fake_state({"_node_cfg": {"old": True}})
    _run_coro(_wrap_program_node(h, {"id": "v", "condition": "x"})(state))
    assert seen["cfg"] == {"id": "v", "condition": "x"}   # 调用期内注入
    assert state.scratchpad.get("_node_cfg") == {"old": True}  # 调用后还原


def test_wrap_program_node_token_budget():
    calls = []
    async def h(state):
        calls.append(1)
        state.scratchpad["last_usage"] = {"total_tokens": 100}
        return state
    state = _fake_state({"_program_budget": {"max_tokens": 100, "deadline_s": 0}})
    # 第 1 次：累计到 100（< 上限），放行
    _run_coro(_wrap_program_node(h, {"id": "x"})(state))
    assert calls == [1] and state.scratchpad["_program_tokens"] == 100
    # 第 2 次：进入前累计 100 >= 上限 100 → 命中预算，h 不再被调用
    _run_coro(_wrap_program_node(h, {"id": "x"})(state))
    assert calls == [1] and state.scratchpad.get("_budget_hit") is True


def test_wrap_program_node_deadline_budget():
    calls = []
    async def h(state):
        calls.append(1)
        return state
    # deadline 已过期（截止时间设为过去）
    state = _fake_state({
        "_program_budget": {"max_tokens": 0, "deadline_s": 10},
        "_program_deadline": __import__("time").monotonic() - 1,
    })
    _run_coro(_wrap_program_node(h, {"id": "x"})(state))
    assert calls == [] and state.scratchpad.get("_budget_hit") is True


def test_program_predecessor_finds_from_node():
    # 程序 verify 应校验「前驱节点产出」，而非 default loop 的 last tool msg
    agent = MagicMock()
    agent.graph_spec = {"edges": [
        {"from": "draft", "to": "check"},
        {"from": "check", "to": "report"},
    ]}
    assert _program_predecessor(agent, "check") == "draft"
    assert _program_predecessor(agent, "report") == "check"
    assert _program_predecessor(agent, "missing") is None
    # 无 graph_spec / 空边也不崩
    assert _program_predecessor(MagicMock(graph_spec=None), "x") is None


def test_wrap_program_node_captures_node_out():
    # 捕获本程序节点产出 → _node_out[nid]，供后续 verify 契约校验前驱
    captured = {}
    async def h(state):
        state.messages = [{"role": "assistant", "content": "RESULT_OK 草稿完成"}]
        captured["ran"] = True
        return state
    state = _fake_state()
    state.messages = []
    _run_coro(_wrap_program_node(h, {"id": "draft"})(state))
    assert captured.get("ran")
    assert state.scratchpad["_node_out"]["draft"] == "RESULT_OK 草稿完成"


def test_program_successor_and_route_or():
    # 路由修复：条件路由器（route_llm/route_tool/route_verify）须沿程序边路由，
    # 而非默认代理语义（done→final_node / verify→llm_node）。
    agent = MagicMock()
    agent.graph_spec = {"edges": [
        {"from": "draft", "to": "check"},
        {"from": "check", "to": "report"},
    ]}
    assert _program_successor(agent, "draft") == "check"
    assert _program_successor(agent, "check") == "report"
    assert _program_successor(agent, "report") is None  # 尽头 → None
    # _program_route_or：有后继走后继，无后继回落 fallback（final_node）
    st = _fake_state({"_program_current": "draft"})
    assert _program_route_or(agent, st, "final_node") == "check"
    st2 = _fake_state({"_program_current": "report"})
    assert _program_route_or(agent, st2, "final_node") == "final_node"
    # 默认 loop（无 _program_current）→ None，零影响
    assert _program_route_or(agent, _fake_state(), "final_node") is None


def test_verify_circuit_break_honors_program_edges():
    # 程序 verify 节点：通过→沿后继边；未通过且未熔断→回炉前驱；熔断→final_node。
    agent = MagicMock()
    agent.max_verifications = 2
    agent.graph_spec = {"edges": [{"from": "draft", "to": "check"}]}

    # 1) 通过 → 沿后继（check 无后继 → final_node）
    st = _fake_state({"_program_current": "check", "_verify_issue": None})
    assert _verify_circuit_break(agent, st) == "final_node"

    # 2) 未通过且未熔断 → 回炉前驱 draft（retry）
    st = _fake_state({"_program_current": "check", "_verify_issue": "缺标记",
                      "_verify_attempts": 1})
    assert _verify_circuit_break(agent, st) == "draft"

    # 3) 熔断（attempts>max）→ final_node 降级收尾
    st = _fake_state({"_program_current": "check", "_verify_issue": "缺标记",
                      "_verify_attempts": 3})
    assert _verify_circuit_break(agent, st) == "final_node"

    # 4) 默认 loop（无 _program_current）→ 原语义不变（通过→llm_node）
    st = _fake_state({"_verify_issue": None})
    assert _verify_circuit_break(agent, st) == "llm_node"


def _run_coro(coro):
    import asyncio
    return asyncio.run(coro)


# ============ Stage 2：build_graph clobber 修复 ============

def _mock_agent_for_build(spec):
    """构造最小 agent mock，足以驱动 build_graph（不实际跑图）。"""
    agent = MagicMock()
    agent._step_saver = None
    agent.router = MagicMock()
    agent.registry = MagicMock()
    agent.registry.list_tools.return_value = []
    agent.ledger = MagicMock(); agent.ledger.attach = MagicMock()
    agent.tracer = MagicMock(); agent.tracer.attach = MagicMock()
    agent.max_verifications = 2
    agent.enable_planning = False
    agent.enable_verification = True
    agent.scene_hint = None
    agent.max_steps = 40
    agent._active_model = MagicMock(return_value="x")
    agent._catalog_prompt = MagicMock(return_value="")
    # 真实默认拓扑结构（带 nodes/edges），否则 build_graph 在消费期崩溃
    agent._load_graph_spec = MagicMock(return_value={
        "version": 1, "entry_default": "planner_node", "entry_no_plan": "llm_node",
        "nodes": [
            {"id": "llm_node", "handler": "llm_node", "router": "route_llm", "max_retries": 1},
            {"id": "tool_node", "handler": "tool_node", "router": "route_tool"},
            {"id": "final_node", "handler": "final_node"},
        ],
        "edges": [
            {"from": "llm_node", "to": "tool_node"},
            {"from": "tool_node", "to": "final_node"},
        ],
    })
    agent.graph_spec = spec
    return agent


def test_build_graph_respects_preset_spec():
    # 程序拓扑已预设 → build_graph 不得覆盖（路由前置能生效的根）
    prog_spec = _make_artifact().to_graph_spec()
    agent = _mock_agent_for_build(prog_spec)
    build_graph(agent)
    assert agent.graph_spec is prog_spec, "clobber 修复失效：graph_spec 被覆盖"
    assert agent.app is not None


def test_build_graph_falls_back_when_none():
    agent = _mock_agent_for_build(None)
    build_graph(agent)
    # 无预设时应回落 _load_graph_spec（真实默认拓扑，含 nodes）
    assert "nodes" in agent.graph_spec, "无预设时应回落 _load_graph_spec"


def test_to_graph_spec_marks_program_nodes():
    spec = _make_artifact().to_graph_spec()
    assert all(n.get("__program__") is True for n in spec["nodes"])
    # budget 透传到 extensions
    assert spec["extensions"]["budget"] == {
        "max_tokens": 0, "max_steps": 0, "deadline_s": 0}
    # 带预算也应透传
    art = _make_artifact()
    art.budget = Budget(max_tokens=500, max_steps=20, deadline_s=30)
    ext = art.to_graph_spec()["extensions"]["budget"]
    assert ext == {"max_tokens": 500, "max_steps": 20, "deadline_s": 30}


# ============ Stage 2：ledger 摊销数据来源（program_id 打标 + 真实 baseline） ============
# 锁定「接通 ledger.amortize 测量」的关键修复：
#  - _on_end 优先从 state.scratchpad["_program_id"] 取 program_id
#    （SynapseState 无 meta 字段，旧实现读 state.meta 永远 {} → program_id 错标为 tid）；
#  - amortize 用真实默认 loop baseline（exec_costs("loop:<pid>") 均值）作分母，
#    而非程序自身成本自我比较（旧实现 loop_per_run=avg(execs) 概念错误）。

def _state_with(tid, scratch):
    """复用 _fake_state，但允许指定 thread_id（exec_costs 按 thread 分组）。"""
    s = _fake_state(scratch)
    s.thread_id = tid
    return s


def _make_ledger():
    db = os.path.join(tempfile.mkdtemp(), "ledger_test.db")
    lg = GraphLedger(db_path=db)
    lg._init_db()  # 直接初始化（避免还要挂一个 app）
    return lg


def test_ledger_on_end_uses_scratch_program_id():
    # 程序运行打 prog-demo；baseline 运行打 loop:prog-demo；无标记回落 tid。
    # 三者必须各自成 tag，互不污染。
    lg = _make_ledger()
    st_prog = _state_with("progt", {"_program_id": "prog-demo",
                                    "last_usage": {"total_tokens": 31536}})
    _run_coro(lg._on_end("llm_node", st_prog))
    st_loop = _state_with("loopt", {"_program_id": "loop:prog-demo",
                                    "last_usage": {"total_tokens": 32418}})
    _run_coro(lg._on_end("llm_node", st_loop))
    # SynapseState 无 meta 字段 → 无 _program_id 时回落 tid，不崩、不误标
    st_fall = _state_with("fallt", {})
    _run_coro(lg._on_end("llm_node", st_fall))

    assert lg.exec_costs("prog-demo") == [31536], lg.exec_costs("prog-demo")
    assert lg.exec_costs("loop:prog-demo") == [32418], lg.exec_costs("loop:prog-demo")
    # 回落 tid 的那条独立成 tag（无 usage → 0 token），证明未污染前两者
    assert lg.exec_costs("fallt") == [0], lg.exec_costs("fallt")


def test_ledger_compile_cost_roundtrip():
    lg = _make_ledger()
    assert lg.compile_cost("pX") is None  # 无记录 → None
    lg.record_compile("pX", 0.069, nodes=4, note="materialize")
    assert lg.compile_cost("pX") == 0.069, lg.compile_cost("pX")
    # 最近一次优先（同一 program 重编译）
    lg.record_compile("pX", 1.2, nodes=4, note="recompile")
    assert lg.compile_cost("pX") == 1.2, lg.compile_cost("pX")


def test_ledger_amortize_real_baseline():
    # 真实默认 loop baseline（loop:<pid> 均值）作分母 → baseline_estimated=False；
    # 程序跳过每轮 re-planning 故首轮即交叉。
    lg = _make_ledger()
    for tid, tok in (("pa", 31536), ("pb", 31480), ("pc", 31700)):
        st = _state_with(tid, {"_program_id": "progA",
                               "last_usage": {"total_tokens": tok}})
        _run_coro(lg._on_end("llm_node", st))
    for tid, tok in (("la", 32418), ("lb", 31342), ("lc", 31351)):
        st = _state_with(tid, {"_program_id": "loop:progA",
                               "last_usage": {"total_tokens": tok}})
        _run_coro(lg._on_end("llm_node", st))

    res = lg.amortize("progA", compile_cost=0, runs=10, loop_per_run=None)
    assert res["baseline_estimated"] is False, res
    assert res["recorded_program_runs"] == 3, res
    assert res["recorded_loop_runs"] == 3, res
    # loop_per_run_est = 均值(32418, 31342, 31351) = 31703.67 → 31704
    assert 31600 < res["loop_per_run_est"] < 31800, res["loop_per_run_est"]
    # 真实 baseline 略贵于程序 → 首轮即交叉
    assert res["crossover_run"] == 1, res["crossover_run"]
    assert len(res["program_cumulative"]) == 10
    assert len(res["loop_cumulative"]) == 10
    # 首轮起程序累积即 ≤ loop 累积
    assert res["program_cumulative"][0] <= res["loop_cumulative"][0]


def test_ledger_amortize_falls_back_to_estimated():
    # 无 loop baseline 时退化用程序自身均值占位，并标 baseline_estimated=True（曲线不可信）。
    lg = _make_ledger()
    for tid, tok in (("x1", 1000), ("x2", 2000)):
        st = _state_with(tid, {"_program_id": "progB",
                               "last_usage": {"total_tokens": tok}})
        _run_coro(lg._on_end("llm_node", st))
    res = lg.amortize("progB", compile_cost=0, runs=5)
    assert res["baseline_estimated"] is True, res
    assert res["loop_per_run_est"] == 1500, res  # (1000+2000)/2


def test_ledger_fail_safe_without_db():
    # 设计纪律：DB 不可用绝不冒泡进 agent 主流程。
    lg = GraphLedger(db_path="/nonexistent_dir_x/ledger.db")
    app = MagicMock()
    app.on_node_start = MagicMock()
    app.on_node_end = MagicMock()
    lg.attach(app)  # _init_db 失败被吞，仍完成钩子挂载
    assert app.on_node_start.called and app.on_node_end.called
    # _on_end 在 DB 不可写时仍不冒泡
    st = _state_with("ft", {"_program_id": "p", "last_usage": {"total_tokens": 1}})
    _run_coro(lg._on_end("llm_node", st))
    # 查询在 DB 损坏时返回空而非抛
    assert lg.exec_costs("p") == []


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
