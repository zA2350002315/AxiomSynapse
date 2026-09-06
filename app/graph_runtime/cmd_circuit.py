"""graph_runtime/cmd_circuit.py — 命令类工具窗口失败熔断。

背景：现有所有护栏都依赖「严格连续失败」——成功即清零。但命令类工具（powershell 等）
常出现「超时失败夹杂零星成功短命令」：零星成功把 streak 清零，导致各类熔断阈值失效，
模型陷入反复重试超时命令的无效循环。故改用「滑动窗口失败占比」：最近 W 次里 ≥N 次
失败/超时即熔断，不被零星成功骗过。
"""
from __future__ import annotations

from collections import deque
from typing import Optional

from synapse_agent import SynapseState
from app.config import get_config

# 命令类工具（shell/终端执行类）窗口失败熔断
CMD_EXEC_HINTS = ("powershell", "shell", "terminal", "bash", "cmd", "zsh", "sh")


def _get_circuit_config():
    """从统一配置获取命令熔断配置（动态读取，支持运行时变更）。"""
    cfg = get_config()
    return cfg.tools.cmd_circuit_window, cfg.tools.cmd_circuit_fails


def is_cmd_exec_tool(name: str) -> bool:
    """判断工具是否为命令/终端执行类（超时卡死重灾区）。"""
    n = (name or "").lower()
    if not n:
        return False
    return any(h in n for h in CMD_EXEC_HINTS)


def cmd_circuit_fails(window) -> int:
    """统计窗口内失败次数。"""
    return sum(1 for _ok in window if not _ok)


def cmd_circuit_should_reject(agent, state: SynapseState, action: str) -> bool:
    """执行前判定：上一轮窗口已满 → 应拒绝执行（避免继续超时卡死）。"""
    if not is_cmd_exec_tool(action):
        return False
    _, fails_threshold = _get_circuit_config()
    _w = agent._cmd_fail_windows.get(state.thread_id, {}).get(action)
    return _w is not None and cmd_circuit_fails(_w) >= fails_threshold


def cmd_circuit_update(state: SynapseState, agent, action: str, ok: bool) -> Optional[str]:
    """执行后：更新命令类工具滑动窗口并决定熔断/解锁。返回 'break' | 'release' | None。

    - 窗口内失败 ≥ 阈值 → 熔断：拒绝后续执行 + 强制收尾（done）。
    - 窗口稀释到阈值下且当前锁=该工具 → 解除熔断，允许重试。
    """
    if not is_cmd_exec_tool(action):
        return None
    window_size, fails_threshold = _get_circuit_config()
    # 窗口是运行时瞬态：存 agent 实例（per-thread），不落 state.scratchpad——
    # deque 无法被 checkpoint 序列化。
    state.scratchpad.pop("_cmd_fail_window", None)
    _wins = agent._cmd_fail_windows.setdefault(state.thread_id, {})
    _dq = _wins.get(action) or deque(maxlen=window_size)
    _dq.append(bool(ok))
    _wins[action] = _dq
    _fails = cmd_circuit_fails(_dq)
    _locked = (state.scratchpad.get("_stop_lock") == action
               or agent._tool_stop_locks.get(state.thread_id) == action)
    if _fails >= fails_threshold:
        state.scratchpad["_stop_lock"] = action
        if not state.scratchpad.get("_subgraph"):
            agent._tool_stop_locks[state.thread_id] = action
        state.scratchpad["done"] = True
        state.scratchpad["_forced_wrapup"] = True
        return "break"
    if _fails < CMD_CIRCUIT_FAILS and _locked:
        state.scratchpad["_stop_lock"] = None
        if not state.scratchpad.get("_subgraph"):
            agent._tool_stop_locks.pop(state.thread_id, None)
        return "release"
    return None
