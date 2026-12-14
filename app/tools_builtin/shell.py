"""shell.py — 统一本机命令与 Python 沙箱执行原语（替代 powershell + code_exec 分裂）。

- 默认 ``python=False``：非交互执行 PowerShell（Windows）/ bash（POSIX），默认工作目录为 ``sandbox._workdir()``；
- ``python=True``：走 ``sandbox.run_code()`` 安全沙箱执行 Python 片段；
- 超时强杀进程树并保留已产生的部分输出；
- 输出超过 8,000 字符自动落盘 ``tool_outputs/``，返回头（2,500）+ 尾（1,500）预览与精确 ``read_file`` 行号指针。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from app.infra import sandbox

_OFFLOAD_THRESHOLD = 8000
_HEAD_PREVIEW = 2500
_TAIL_PREVIEW = 1500


def _decode_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    if raw.count(b"\x00") > max(1, len(raw) // 4):
        text = raw.decode("utf-16-le", errors="replace")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gbk", errors="replace")
    text = text.strip()
    if "#< CLIXML" in text or "<Objs " in text:
        text = re.sub(r'<S S="Error">(.*?)</S>', r"\1", text, flags=re.S)
        text = re.sub(r"<[^>]+>", "", text)
        text = text.replace("_x000D__x000A_", "\n").replace("_x000D_", "").strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def _maybe_offload(text: str, workdir: Path) -> str:
    if len(text) <= _OFFLOAD_THRESHOLD:
        return text
    out_dir = workdir / "tool_outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    fname = f"shell_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.log"
    fp = out_dir / fname
    fp.write_text(text, encoding="utf-8")
    total_lines = len(text.splitlines())
    head = text[:_HEAD_PREVIEW]
    tail = text[-_TAIL_PREVIEW:]
    return (
        f"{head}\n\n"
        f"...[完整输出共 {len(text)} 字符 / {total_lines} 行，已落盘至 {fp}；"
        f"请用 read_file(path={str(fp)!r}, start_line=1, end_line=200) 按行精读]...\n\n"
        f"{tail}"
    )


def shell(command: str, cwd: str = "", timeout: int = 60, python: bool = False) -> str:
    """在当前工作区执行本机 Shell 命令（Windows PowerShell / POSIX bash）或 Python 沙箱代码。

    Args:
        command: 要执行的命令字符串（或 ``python=True`` 时的 Python 代码）。
        cwd: 可选执行目录（绝对路径或相对当前工作区；默认当前工作区）。
        timeout: 超时秒数（默认 60s，上限由 SA_POWERSHELL_MAX_TIMEOUT 控制，默认 600s）。
        python: True 时在 Python 沙箱中执行 ``command``（AST 安全检查）。
    """
    from synapse_agent.tools import tool_error

    cmd_text = (command or "").strip()
    if not cmd_text:
        return tool_error("invalid_params", "shell command 不能为空", retryable=True)

    wd = sandbox._workdir().resolve()
    if cwd:
        cpath = Path(cwd).expanduser()
        run_dir = cpath.resolve() if cpath.is_absolute() else (wd / cpath).resolve()
        if not run_dir.is_dir():
            return tool_error("invalid_path", f"工作目录不存在：{run_dir}", retryable=True)
    else:
        run_dir = wd

    max_timeout = int(os.environ.get("SA_POWERSHELL_MAX_TIMEOUT", "600"))
    eff_timeout = max(1, min(int(timeout or 60), max_timeout))
    t0 = time.perf_counter()

    if python:
        try:
            res = sandbox.run_code(cmd_text, timeout=eff_timeout)
            if getattr(res, "is_timeout", False):
                raise TimeoutError(f"Python 代码执行超过 {eff_timeout}s 已被终止。")
            dur_ms = int((time.perf_counter() - t0) * 1000)
            body = _maybe_offload(res.format(), wd)
            rc = getattr(res, "exit_code", getattr(res, "returncode", 0 if getattr(res, "ok", True) else 1))
            return f"[shell/python exit={rc} duration={dur_ms}ms cwd={run_dir}]\n{body}"
        except sandbox.SandboxError as exc:
            return tool_error("sandbox_denied", str(exc), retryable=False)
        except TimeoutError:
            raise
        except Exception as exc:  # noqa: BLE001
            return tool_error("tool_error", f"{type(exc).__name__}: {str(exc)[:300]}", retryable=False)

    if os.name == "nt":
        exe = (
            shutil.which("pwsh")
            or shutil.which("powershell")
            or r"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.EXE"
        )
        argv = [exe, "-NoProfile", "-NonInteractive", "-NoLogo", "-Command", cmd_text]
        cflags = subprocess.CREATE_NO_WINDOW
    else:
        exe = shutil.which("bash") or "/bin/sh"
        argv = [exe, "-lc", cmd_text]
        cflags = 0

    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(run_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=cflags,
        )
        try:
            out, _ = proc.communicate(timeout=eff_timeout)
        except subprocess.TimeoutExpired:
            sandbox._kill_tree(proc)
            partial = b""
            try:
                partial, _ = proc.communicate(timeout=5)
            except Exception:  # noqa: BLE001
                partial = b""
            ptext = _decode_bytes(partial)
            if len(ptext) > 1500:
                ptext = ptext[:1500] + f"\n...[部分输出截断，共 {len(ptext)} 字符]"
            msg = f"命令超过 {eff_timeout}s 已被终止（进程树已清理）。"
            if ptext:
                msg += f"\n[超时前已产生的部分输出]\n{ptext}\n[/部分输出]"
            raise TimeoutError(msg)

        dur_ms = int((time.perf_counter() - t0) * 1000)
        text = _maybe_offload(_decode_bytes(out or b""), wd)
        header = f"[shell exit={proc.returncode} duration={dur_ms}ms cwd={run_dir}]"
        return f"{header}\n{text}" if text else f"{header}\n(无输出)"
    except TimeoutError:
        raise
    except OSError as exc:
        return tool_error("launch_error", f"无法启动 Shell：{exc}", retryable=False)
