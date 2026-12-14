"""graph_runtime/cmd_circuit.py — 命令类工具窗口失败熔断。"""
from __future__ import annotations

from collections import deque
from typing import Optional

from synapse_agent import SynapseState
from app.config import get_config
from app.services.state_schema import sp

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
    """执行后：更新命令类工具滑动窗口并决定熔断/解锁。返回 'break' | 'release' | None。"""
    if not is_cmd_exec_tool(action):
        return None
    window_size, fails_threshold = _get_circuit_config()
    sp.pop(state, "_cmd_fail_window", None)
    _wins = agent._cmd_fail_windows.setdefault(state.thread_id, {})
    _dq = _wins.get(action) or deque(maxlen=window_size)
    _dq.append(bool(ok))
    _wins[action] = _dq
    _fails = cmd_circuit_fails(_dq)
    _locked = (sp.get(state, "_stop_lock") == action
               or agent._tool_stop_locks.get(state.thread_id) == action)
    if _fails >= fails_threshold:
        sp.set(state, "_stop_lock", action)
        if not sp.get(state, "_subgraph"):
            agent._tool_stop_locks[state.thread_id] = action
        state.done = True
        sp.set(state, "_forced_wrapup", True)
        return "break"
    if _fails < fails_threshold and _locked:
        sp.set(state, "_stop_lock", None)
        if not sp.get(state, "_subgraph"):
            agent._tool_stop_locks.pop(state.thread_id, None)
        return "release"
    return None
