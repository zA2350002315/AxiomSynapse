"""语义循环检测（ASI11）：同工具 + 换近义词/等价改写的重复调用 → 软提示/硬锁。

回归（2026-09-03）：弱模型对同一意图常"换 7 种说法"反复检索/改写，既有的 _args_key
精确匹配（==）拦不住。本模块验证 graph_runtime 定义的 _token_sig/_jaccard 与
agent_engine._check_semantic_loop 的累计软提示与硬锁机制。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from app.agent_engine import ToolAgent, SynapseState
from app.memory_store import MemoryStore


def _mk_agent(tmp_path):
    """最小可用的 ToolAgent（无脚本，仅用于直接调用 _check_semantic_loop）。"""
    agent = ToolAgent(
        api_key="x", echo=False,
        memory=MemoryStore(str(tmp_path / "m.db")),
        llm_adapter=None,  # 本单元测试不发模型请求
        active_groups=[],
        enable_planning=False,
    )
    return agent


def _args_key(args: dict) -> str:
    """复刻 graph_runtime._args_key 的精确指纹（测试构造 tool_calls_log 用）。"""
    import json
    return json.dumps(args, sort_keys=True, ensure_ascii=False)[:240]


def test_semantic_loop_soft_then_hard_lock(tmp_path):
    """换词同义反复：达 _SEM_HIT_MIN 软提示，达 _SEM_LOCK_N 硬锁工具。"""
    from app.graph_runtime import _SEM_HIT_MIN
    agent = _mk_agent(tmp_path)
    st = SynapseState(thread_id="t1", messages=[], scratchpad={})
    log = st.scratchpad.setdefault("tool_calls_log", [])

    # 同一检索意图，各次参数各不相同但键同值近（换词但不换目的），词袋高度重叠
    variants = [
        {"keyword": "pixel art game scene"},
        {"keyword": "pixel art scene game"},
        {"keyword": "pixel scene art game"},
        {"keyword": "pixel game scene art"},
        {"keyword": "pixel art game design scene"},
        {"keyword": "pixel art scene game design"},
        {"keyword": "pixel style game scene"},
        {"keyword": "pixel art game visual scene"},
    ]
    # 逐次执行（每新变体 +1），记录阈值命中
    reached_soft = False
    locked = False
    for v in variants:
        log.append({"name": "search_models", "ok": True, "error": None,
                    "args_key": _args_key(v)})
        r = agent._check_semantic_loop(st, "search_models", v, warn="")
        if r:
            locked = True
            break
        if "语义相近" in (st.scratchpad.get("anomaly_warning") or ""):
            reached_soft = True
    assert reached_soft, "换词累计应达到软提示（_SEM_HIT_MIN）"
    assert locked, "继续换词应触发硬锁（_SEM_LOCK_N）"
    assert st.scratchpad.get("_stop_lock") == "search_models", "应锁定 search_models"
    assert "锁定禁止再调用" in (st.scratchpad.get("anomaly_warning") or "")


def test_semantic_loop_precise_args_not_flagged(tmp_path):
    """完全相同参数（等价于 _args_key 相等）不进语义累计→不误伤精确重复场景。

    精确重复由既有的 ASI10 分支处理；语义检测必须排除『完全一致』，避免重复计数。
    """
    agent = _mk_agent(tmp_path)
    st = SynapseState(thread_id="t1", messages=[], scratchpad={})
    log = st.scratchpad.setdefault("tool_calls_log", [])
    # 三次完全相同参数 → 语义检测应判定"非换词"（args_key 全等），不累计 → 不触发语义锁
    for _ in range(3):
        a = {"keyword": "pixel world"}
        log.append({"name": "search_models", "ok": True, "error": None,
                    "args_key": _args_key(a)})
        agent._check_semantic_loop(st, "search_models", a, warn="")
    # 完全相同参数始终被 e.get("args_key")==cur 排除 → 语义锁绝不触发
    assert "search_models" not in (st.scratchpad.get("_stop_lock") or ""), \
        "完全相同参数不应触发语义锁（该场景由 ASI10 精确分支处理）"
    assert "_sem_hits_search_models" not in st.scratchpad or \
        st.scratchpad["_sem_hits_search_models"] == 0, "完全相同参数不应计入语义累计"


def test_semantic_loop_different_tools_not_confused(tmp_path):
    """不同工具即使参数词袋接近，也不混淆（按 name 过滤历史）。"""
    agent = _mk_agent(tmp_path)
    st = SynapseState(thread_id="t1", messages=[], scratchpad={})
    log = st.scratchpad.setdefault("tool_calls_log", [])
    # 连续调 make_image（不同工具），search_models 无历史 → 不触发语义锁
    for i in range(4):
        a = {"prompt": f"a beautiful scene number {i}"}
        log.append({"name": "make_image", "ok": True, "error": None,
                    "args_key": _args_key(a)})
        r = agent._check_semantic_loop(st, "make_image", a, warn="")
        assert r is False, "不同数值的 make_image 参数不应判为语义循环"
        assert "search_models" not in (st.scratchpad.get("_stop_lock") or "")


def test_semantic_loop_no_tool_log_noop(tmp_path):
    """空 tool_calls_log 或 args=None 时安全返回（不崩溃）。"""
    agent = _mk_agent(tmp_path)
    st = SynapseState(thread_id="t1", messages=[], scratchpad={})
    r = agent._check_semantic_loop(st, "search_models", None, warn="")
    assert r is False
    st2 = SynapseState(thread_id="t2", messages=[], scratchpad={})
    r2 = agent._check_semantic_loop(st2, "search_models", {"keyword": "x"}, warn="")
    assert r2 is False, "空历史不误判"


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        for fn in [test_semantic_loop_soft_then_hard_lock,
                   test_semantic_loop_precise_args_not_flagged,
                   test_semantic_loop_different_tools_not_confused,
                   test_semantic_loop_no_tool_log_noop]:
            fn(Path(td))
            print(f"PASS {fn.__name__}")