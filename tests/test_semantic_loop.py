"""语义循环检测（ASI11）：同工具 + 换近义词/等价改写的重复调用 → 硬锁。

回归（2026-09-03）：弱模型对同一意图常"换 7 种说法"反复检索/改写，既有的 _args_key
精确匹配（==）拦不住。本模块验证 agent_engine._check_semantic_loop 的累计硬锁机制。

2026-09-06 更新：软提示档（_SEM_HIT_MIN / anomaly_warning 字段）随 09-03"引擎提醒
画蛇添足"拍板整体移除——只剩累计达 _SEM_LOCK_N 即硬锁的副作用。签名同步去掉 warn
参数。首次调用不计（无历史可对比，谈不上"重复"），此后每次语义相近的换词调用 +1。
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


def test_semantic_loop_hard_lock_after_repeats(tmp_path):
    """换词同义反复：累计达 _SEM_LOCK_N 即硬锁工具（软提示档已移除，无中间反馈）。"""
    from app.graph_runtime import _SEM_LOCK_N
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
    # 首次调用无历史不计；此后每次语义相近 +1 → 第 (_SEM_LOCK_N+1) 次调用触发锁
    locked_at = None
    for i, v in enumerate(variants, 1):
        log.append({"name": "search_models", "ok": True, "error": None,
                    "args_key": _args_key(v)})
        if agent._check_semantic_loop(st, "search_models", v):
            locked_at = i
            break
    assert locked_at == _SEM_LOCK_N + 1, \
        f"首次不计、其后每次 +1，应在第 {_SEM_LOCK_N + 1} 次调用锁（实际 {locked_at}）"
    assert st.scratchpad.get("_stop_lock") == "search_models", "应锁定 search_models"
    assert agent._tool_stop_locks["t1"] == "search_models"
    assert "anomaly_warning" not in st.scratchpad, "软提示字段不应再出现"


def test_semantic_loop_precise_args_not_flagged(tmp_path):
    """完全相同参数（等价于 _args_key 相等）不进语义累计→不误伤精确重复场景。

    精确重复由既有的 ASI10 分支处理（_check_anomaly 同参硬锁）；语义检测必须排除
    『完全一致』，避免重复计数。
    """
    agent = _mk_agent(tmp_path)
    st = SynapseState(thread_id="t1", messages=[], scratchpad={})
    log = st.scratchpad.setdefault("tool_calls_log", [])
    # 三次完全相同参数 → 语义检测应判定"非换词"（args_key 全等），不累计 → 不触发语义锁
    for _ in range(3):
        a = {"keyword": "pixel world"}
        log.append({"name": "search_models", "ok": True, "error": None,
                    "args_key": _args_key(a)})
        r = agent._check_semantic_loop(st, "search_models", a)
        assert r is False, "完全相同参数不应触发语义锁"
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
    # 连续调 make_image（不同工具），search_models 无历史 → 不触发语义锁。
    # 注意 make_image 参数词袋高度重叠会累计，但 4 次 < _SEM_LOCK_N，不会锁。
    for i in range(4):
        a = {"prompt": f"a beautiful scene number {i}"}
        log.append({"name": "make_image", "ok": True, "error": None,
                    "args_key": _args_key(a)})
        r = agent._check_semantic_loop(st, "make_image", a)
        assert r is False, "未达硬锁阈值不应返回 True"
        assert "search_models" not in (st.scratchpad.get("_stop_lock") or "")
        assert "make_image" not in (st.scratchpad.get("_stop_lock") or ""), \
            "4 次语义相近（累计 3）未达 _SEM_LOCK_N，不应锁"


def test_semantic_loop_no_tool_log_noop(tmp_path):
    """空 tool_calls_log 或 args=None 时安全返回（不崩溃）。"""
    agent = _mk_agent(tmp_path)
    st = SynapseState(thread_id="t1", messages=[], scratchpad={})
    r = agent._check_semantic_loop(st, "search_models", None)
    assert r is False
    st2 = SynapseState(thread_id="t2", messages=[], scratchpad={})
    r2 = agent._check_semantic_loop(st2, "search_models", {"keyword": "x"})
    assert r2 is False, "空历史不误判"
    # 已有止损锁（失败/精确重复）时语义检测让位
    st3 = SynapseState(thread_id="t3", messages=[], scratchpad={"_stop_lock": "other_tool"})
    log3 = st3.scratchpad.setdefault("tool_calls_log", [])
    for v in [{"keyword": "a b c d"}, {"keyword": "a b c e"}, {"keyword": "a b c f"}]:
        log3.append({"name": "search_models", "ok": True, "error": None,
                     "args_key": _args_key(v)})
        r3 = agent._check_semantic_loop(st3, "search_models", v)
        assert r3 is False, "已有 _stop_lock 时应让位（单值锁不被顶掉）"
    assert st3.scratchpad.get("_stop_lock") == "other_tool", "既有锁应保持不被覆盖"


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        for fn in [test_semantic_loop_hard_lock_after_repeats,
                   test_semantic_loop_precise_args_not_flagged,
                   test_semantic_loop_different_tools_not_confused,
                   test_semantic_loop_no_tool_log_noop]:
            fn(Path(td))
            print(f"PASS {fn.__name__}")
