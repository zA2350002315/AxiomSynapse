"""exec.py — 兼容执行别名（code_exec / powershell / estimate_tokens），统一复用 shell.py 内核。"""
from __future__ import annotations

import re

from .shell import shell

def estimate_tokens(text: str) -> int:
    """近似 token 估算（stdlib 零依赖）：中文 1 token/字 + 其他 4 字符/token。"""
    if not text:
        return 0
    cn = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return cn + (len(text) - cn) // 4 + 1

def code_exec(code: str, timeout: int = 30) -> str:
    """兼容别名：在工作区 Python 沙箱中执行代码。"""
    from app.infra import sandbox
    from synapse_agent.tools import tool_error
    try:
        r = sandbox.run_code(code, timeout=int(timeout))
        if getattr(r, "is_timeout", False):
            raise TimeoutError(f"代码执行超时（超过 {timeout}s 已被终止）。")
        return r.format()
    except sandbox.SandboxError as exc:
        return tool_error("sandbox_denied", str(exc), retryable=False)
    except TimeoutError:
        raise
    except Exception as exc:  # noqa: BLE001
        return tool_error("tool_error", f"{type(exc).__name__}: {str(exc)[:300]}", retryable=False)

_SHELL_HDR_RE = re.compile(r"^\[shell exit=(-?\d+)[^\]]*\]\n?", re.S)

def powershell(command: str, timeout: int = 60) -> str:
    """兼容别名：委托统一 shell 原语执行，保留历史输出契约（exit=0 省略前缀，非零保留 [exit=N]）。"""
    out = shell(command=command, timeout=timeout, python=False)
    m = _SHELL_HDR_RE.match(out)
    if not m:
        return out
    rc = int(m.group(1))
    body = out[m.end():].strip()
    if len(body) > 6000:
        body = body[:6000] + f"\n...[输出截断，共 {len(body)} 字符]"
    prefix = "" if rc == 0 else f"[exit={rc}]\n"
    return (prefix + body) or "(无输出)"
