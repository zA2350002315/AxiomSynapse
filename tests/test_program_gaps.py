"""程序范式三 Gap 修复的单测（零 token，ScriptedLLM 离线）：

- Gap 1 确定性执行：tool 入口程序不经任何 LLM 轮即执行声明工具/参数（修死节点）；
  上游产出经 _node_out 注入 llm 槽位；敏感声明工具先挂审批（fail-closed）；
- Gap 2 tier 消费：SA_TIER_* 环境变量 > models.json purpose 条目；
- Gap 3 验收门通电：无测试/未过的程序仅登记不参与自动路由，显式 @program 直呼不受限。

纯函数 helper（_program_data_sources / _approval_target）直测；e2e 用真图 + mock 工具。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
import sys  # noqa: E402

sys.path.insert(0, str(ROOT))  # noqa: E402

import pytest  # noqa: E402

from app.agent_engine import ToolAgent  # noqa: E402
from app.graph_runtime import (  # noqa: E402
    _approval_target,
    _program_data_sources,
    _program_node_cfg,
)
from app.models.models_config import model_for_tier  # noqa: E402
from app.program.runner import ProgramRunner  # noqa: E402
from app.program.schema import ProgramArtifact  # noqa: E402
from synapse_agent import BaseLLMAdapter, LLMResult  # noqa: E402


def _run(coro):
    return asyncio.run(coro)


class ScriptedLLM(BaseLLMAdapter):
    """脚本化 LLM：按序弹出回答；额外记录每次调用（供断言轮次与注入内容）。"""

    model = "scripted"

    def __init__(self, script):
        self._script = list(script)
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        item = self._script.pop(0) if self._script else "（脚本用尽）"
        return LLMResult(content=item, model=self.model,
                         usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})


def _make_engine(script):
    """真引擎 + 本地 mock 工具（不连 MCP），不 build 图（由 materialize 负责）。"""
    llm = ScriptedLLM(script)
    eng = ToolAgent(llm_adapter=llm, api_key="x", echo=False, enable_planning=False)
    eng.registry.unregister("get_weather")
    eng.registry.unregister("write_file")

    @eng.registry.tool
    def get_weather(city: str) -> dict:
        """获取城市天气。Args:
        city: 城市名。"""
        return {"city": city, "temp_c": 26, "condition": "多云"}

    @eng.registry.tool
    def write_file(path: str, content: str) -> dict:
        """写文件（敏感操作）。Args:
        path: 路径。
        content: 内容。"""
        return {"written": path, "bytes": len(content)}

    return eng, llm


def _art(nodes, edges, pid="prog_t", tests=None, keywords=None):
    return ProgramArtifact.model_validate({
        "id": pid, "version": 1,
        "task": {"description": "t", "intent": "t"},
        "nodes": nodes, "edges": edges,
        "acceptance": {"tests": tests or [], "pass_n": 1},
        "provenance": {"compiled_by": "manual", "source_task": "t"},
        "match": ({"keywords": keywords, "priority": 1} if keywords else None),
    })


# ---------------- Gap 1a：纯函数 helper ----------------

def test_data_sources_skip_verify_gate():
    """tool → verify → llm：llm 的数据源应上溯过 verify 门直达 tool。"""
    agent = SimpleNamespace(graph_spec={
        "nodes": [
            {"id": "fetch", "handler": "tool_node"},
            {"id": "gate", "handler": "verify_node"},
            {"id": "sum", "handler": "llm_node"},
        ],
        "edges": [{"from": "fetch", "to": "gate"}, {"from": "gate", "to": "sum"}],
    })
    assert _program_data_sources(agent, "sum") == ["fetch"]


def test_data_sources_fan_in():
    agent = SimpleNamespace(graph_spec={
        "nodes": [
            {"id": "a", "handler": "tool_node"}, {"id": "b", "handler": "tool_node"},
            {"id": "sum", "handler": "llm_node"},
        ],
        "edges": [{"from": "a", "to": "sum"}, {"from": "b", "to": "sum"}],
    })
    assert sorted(_program_data_sources(agent, "sum")) == ["a", "b"]


def test_node_cfg_lookup():
    agent = SimpleNamespace(graph_spec={"nodes": [
        {"id": "fetch", "handler": "tool_node", "tool": "get_weather"},
    ]})
    assert _program_node_cfg(agent, "fetch")["tool"] == "get_weather"
    assert _program_node_cfg(agent, "ghost") is None


def test_approval_target_program_fail_closed():
    st = SimpleNamespace(error=None)
    agent = SimpleNamespace(graph_spec={"nodes": [
        {"id": "save", "handler": "tool_node", "__program__": True},
        {"id": "sum", "handler": "llm_node", "__program__": True},
    ]})
    assert _approval_target(agent, st) == "final_node"
    assert "hitl" in (st.error or "")


def test_approval_target_uses_declared_hitl_node():
    agent = SimpleNamespace(graph_spec={"nodes": [
        {"id": "review", "handler": "approval_node", "__program__": True},
    ]})
    assert _approval_target(agent, SimpleNamespace(error=None)) == "review"


def test_approval_target_default_graph_unchanged():
    agent = SimpleNamespace(graph_spec={"nodes": [{"id": "llm_node", "handler": "llm_node"}]})
    assert _approval_target(agent, SimpleNamespace(error=None)) == "approval_node"


# ---------------- Gap 2：tier 消费 ----------------

def test_model_for_tier_env_wins(monkeypatch):
    monkeypatch.setenv("SA_TIER_CHEAP", "deepseek-mini")
    assert model_for_tier("cheap") == "deepseek-mini"
    assert model_for_tier("CHEAP") == "deepseek-mini"


def test_model_for_tier_purpose_fallback(monkeypatch, tmp_path):
    monkeypatch.delenv("SA_TIER_CHEAP", raising=False)
    monkeypatch.setenv("MODELS_FILE", str(tmp_path / "none.json"))
    import app.models.models_config as mc
    monkeypatch.setattr(mc, "MODELS_FILE", tmp_path / "none.json")
    monkeypatch.setattr(mc, "load_models",
                        lambda: {"models": [{"id": "m-fast", "purpose": "cheap"}]})
    assert model_for_tier("cheap") == "m-fast"
    assert model_for_tier("") is None
    assert model_for_tier("ghost") is None


# ---------------- Gap 1b：真图 e2e ----------------

def test_tool_entry_program_runs_without_llm_round(monkeypatch):
    """tool 入口程序：声明工具/参数直接执行，全程仅 llm 槽位一轮（修死节点）。

    tier 解析 monkeypatch 为 None——离线纪律：测试不得因 tiers 表命中而打真网络。"""
    monkeypatch.setattr("app.config.models.model_for_tier", lambda t: None)
    eng, llm = _make_engine(["好的喵"])
    art = _art(
        [{"id": "fetch", "kind": "tool", "tool": "get_weather", "args": {"city": "深圳"}},
         {"id": "sum", "kind": "llm", "tier": "cheap", "prompt": "用一句话汇总天气"}],
        [["fetch", "sum"]], pid="prog_weather")
    runner = ProgramRunner(art)
    runner.materialize(eng)
    out = _run(runner.execute(eng, "tp1", "深圳天气"))
    assert out.get("reply") == "好的喵"
    # tool_calls_log 是提升后的显式字段（串行执行路径直接 append 到 state 字段，
    # 不再落 scratchpad）；读字段而非 scratchpad 键。
    log = eng.sessions["tp1"].tool_calls_log or []
    assert any(c.get("name") == "get_weather" for c in log), "声明工具必须被确定性执行"
    assert len(llm.calls) == 1, "工具步不得烧 LLM 轮"
    assert any("上游节点 fetch 产出" in str(m.get("content", ""))
               for m in llm.calls[0]), "上游产出必须注入 llm 槽位"


def test_sensitive_declared_tool_requires_approval():
    """敏感声明工具：先挂审批不执行（fail-closed）；空脚本保证任何 LLM 轮都可见。"""
    eng, llm = _make_engine([])
    art = _art(
        [{"id": "save", "kind": "tool", "tool": "write_file",
          "args": {"path": "x.txt", "content": "hi"}},
         {"id": "review", "kind": "hitl", "prompt": "确认写入？"},
         {"id": "sum", "kind": "llm", "prompt": "汇报结果"}],
        [["save", "review"], ["review", "sum"]], pid="prog_write")
    runner = ProgramRunner(art)
    runner.materialize(eng)
    out = _run(runner.execute(eng, "tp2", "写文件"))
    assert out.get("pending"), "写类工具必须先挂审批"
    sp = eng.sessions["tp2"].scratchpad
    assert not (sp.get("tool_calls_log") or []), "审批前不得执行"
    assert sp.get("_pending_approval_node") == "save"
    assert len(llm.calls) == 0


# ---------------- Gap 3：验收门通电 ----------------

def test_register_program_gate(tmp_path, monkeypatch):
    monkeypatch.setenv("SA_ARTIFACT_DB", str(tmp_path / "reg.db"))
    monkeypatch.setenv("SA_PROGRAMS_DIR", str(tmp_path / "progs"))
    (tmp_path / "progs").mkdir()
    eng = SimpleNamespace(_programs={}, _routable_programs=set(),
                          _require_program_acceptance=True)
    eng._persist_artifact = ToolAgent._persist_artifact.__get__(eng)
    eng._programs_dir = ToolAgent._programs_dir.__get__(eng)
    eng._program_accepted = ToolAgent._program_accepted.__get__(eng)
    eng._apply_registry_deprecations = lambda: None
    register_program = ToolAgent.register_program.__get__(eng)
    route = ToolAgent._route_program.__get__(eng)
    good = tmp_path / "t_pass.py"
    good.write_text("print('ok')\n", encoding="utf-8")
    bad = tmp_path / "t_fail.py"
    bad.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")

    assert register_program(_art(
        nodes=[{"id": "a", "kind": "llm", "prompt": "x"}], edges=[],
        pid="p_ok", tests=[str(good)], keywords=["周报"])) == "p_ok"
    assert "p_ok" in eng._routable_programs
    assert register_program(_art(
        nodes=[{"id": "a", "kind": "llm", "prompt": "x"}], edges=[],
        pid="p_fail", tests=[str(bad)])) == "p_fail"
    assert "p_fail" not in eng._routable_programs
    assert register_program(_art(
        nodes=[{"id": "a", "kind": "llm", "prompt": "x"}], edges=[],
        pid="p_none")) == "p_none"
    assert "p_none" not in eng._routable_programs
    # 显式 @program 直呼不受验收门限制（用户明确意图）
    assert route("@program p_none") == "p_none"
    # 自动路由只在过验收池里匹配
    assert route("帮我写周报") == "p_ok"
    assert route("p_fail 的独有触发词") is None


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
