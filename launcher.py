"""AxiomSynapse 标准启动器 —— Windows 进程分离 + PID 管理。

用法：
    python launcher.py start    # 启动（分离进程，不随父窗口关闭被杀）
    python launcher.py stop     # 停止
    python launcher.py restart  # 重启
    python launcher.py status   # 查看状态

为什么不用 pythonw.exe：
    pythonw.exe 无控制台，sys.stderr 为 None，部分库（MCP SDK stdio_client
    默认 errlog=sys.stderr）会因此异常。本启动器用 python.exe + DETACHED_PROCESS
    标志，既有完整 stdio 环境，又完全脱离父进程。
"""
from __future__ import annotations

import os
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PID_FILE = ROOT / "data" / "server.pid"
LOG_DIR = ROOT / "data"
ENTRY = "start_with_integrations.py"
PORT = int(os.environ.get("SA_PORT", "8765"))

# Windows 进程创建标志：
# DETACHED_PROCESS       — 不继承父控制台，完全独立
# CREATE_NEW_PROCESS_GROUP — 独立进程组，Ctrl+C 不传播
# CREATE_NO_WINDOW       — 不弹出控制台窗口
DETACHED = 0x00000008  # DETACHED_PROCESS
NEW_GROUP = 0x00000200  # CREATE_NEW_PROCESS_GROUP
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
CREATION_FLAGS = DETACHED | NEW_GROUP | NO_WINDOW


def _python_exe() -> str:
    """优先 venv 的 python.exe，回退系统 python。"""
    venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
    return str(venv_py) if venv_py.exists() else sys.executable


def _read_pid() -> int | None:
    if PID_FILE.exists():
        try:
            return int(PID_FILE.read_text().strip())
        except (ValueError, OSError):
            return None
    return None


def _is_running(pid: int) -> bool:
    """检查 PID 是否在运行（Windows 下用 tasklist，os.kill(pid,0) 不可靠）。"""
    result = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
        capture_output=True, text=True,
    )
    import csv
    return any(len(row) > 1 and row[1] == str(pid) for row in csv.reader(result.stdout.splitlines()))


def _process_info(pid: int) -> dict | None:
    command = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        f"Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}' | "
        "Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True, encoding="utf-8-sig", timeout=10,
        )
        return json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _is_project_process(pid: int) -> bool:
    # Windows venv python.exe delegates to a child using the base interpreter.
    for _ in range(2):
        process = _process_info(pid)
        if not process:
            return False
        executable = Path(process.get("ExecutablePath") or "")
        args = [arg.strip('"') for arg in re.findall(r'"[^"]*"|\S+', process.get("CommandLine") or "")]
        if executable.name.lower() != "python.exe" or len(args) < 2:
            return False
        script = Path(args[1])
        if script.is_absolute():
            return script.resolve() == (ROOT / ENTRY).resolve()
        if script != Path(ENTRY) and args[1:3] != ["-m", "app.fastapi_server"]:
            return False
        if executable.resolve() == (ROOT / ".venv" / "Scripts" / "python.exe").resolve():
            return True
        pid = process.get("ParentProcessId", 0)
    return False


def _wait_for_port(timeout: float = 20.0) -> bool:
    """等待端口就绪。"""
    import socket
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=1):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def cmd_start() -> int:
    pid = _read_pid()
    if pid and _is_running(pid):
        if not _is_project_process(pid):
            print(f"[launcher] PID {pid} 不属于本项目，拒绝操作")
            return 1
        print(f"[launcher] 已在运行 (PID {pid})，如需重启请用 restart")
        return 0

    # 清理可能残留的旧进程（端口占用）
    import socket
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=1):
            pass
    except PermissionError as exc:
        print(f"[launcher] 无法连接本机回环地址 127.0.0.1:{PORT}：{exc}", file=sys.stderr)
        return 1
    except OSError:
        pass  # 端口空闲，正常
    else:
        print(f"[launcher] 端口 {PORT} 被占用，尝试清理...")
        if not _kill_by_port():
            return 1

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stdout_log = open(LOG_DIR / "server.log", "a", encoding="utf-8")
    stderr_log = open(LOG_DIR / "server-error.log", "a", encoding="utf-8")

    proc = subprocess.Popen(
        [_python_exe(), ENTRY],
        cwd=str(ROOT),
        stdout=stdout_log,
        stderr=stderr_log,
        stdin=subprocess.DEVNULL,
        creationflags=CREATION_FLAGS,
        close_fds=True,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )

    PID_FILE.write_text(str(proc.pid))
    print(f"[launcher] 已启动 PID {proc.pid}，等待端口 {PORT} 就绪...")

    if _wait_for_port():
        print(f"[launcher] 服务就绪 → http://127.0.0.1:{PORT}")
        return 0
    else:
        print(f"[launcher] 警告：{PORT} 端口未在 20s 内就绪，检查 data/server.log")
        return 1


def cmd_stop() -> int:
    pid = _read_pid()
    if not pid:
        print("[launcher] 未找到 PID 文件，可能未运行")
        # 尝试按端口找
        return 0 if _kill_by_port() else 1

    if not _is_running(pid):
        print(f"[launcher] PID {pid} 未在运行，清理 PID 文件")
        PID_FILE.unlink(missing_ok=True)
        return 0 if _kill_by_port() else 1

    if not _is_project_process(pid):
        print(f"[launcher] PID {pid} 不属于本项目，拒绝停止")
        return 1
    print(f"[launcher] 停止 PID {pid}...")
    result = subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    if result.returncode != 0 and _is_running(pid):
        print(f"[launcher] 停止 PID {pid} 失败，保留 PID 文件")
        return 1

    PID_FILE.unlink(missing_ok=True)
    if not _kill_by_port():
        return 1
    print("[launcher] 已停止")
    return 0


def _kill_by_port() -> bool:
    """按端口查找并杀掉进程（兜底）。"""
    result = subprocess.run(["netstat", "-ano"], capture_output=True, text=True)
    killed = False
    for line in result.stdout.splitlines():
        if re.search(rf":{PORT}\s", line) and "LISTENING" in line:
            parts = line.split()
            pid = int(parts[-1])
            if not _is_project_process(pid):
                print(f"[launcher] 端口 {PORT} 被非本项目进程 PID {pid} 占用，拒绝关闭")
                return False
            result = subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
            if result.returncode != 0:
                return False
            print(f"[launcher] 清理端口占用进程 PID {pid}")
            killed = True
    if killed:
        time.sleep(1)
    return True


def cmd_restart() -> int:
    if cmd_stop() != 0:
        return 1
    time.sleep(2)
    return cmd_start()


def cmd_status() -> int:
    pid = _read_pid()
    if pid and _is_running(pid):
        print(f"[launcher] 运行中 PID {pid}")
        import socket
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=2):
                print(f"[launcher] 端口 {PORT} 就绪 → http://127.0.0.1:{PORT}")
        except OSError:
            print(f"[launcher] 端口 {PORT} 未响应")
    else:
        print("[launcher] 未运行")
    return 0


COMMANDS = {
    "start": cmd_start,
    "stop": cmd_stop,
    "restart": cmd_restart,
    "status": cmd_status,
}

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "start"
    if cmd not in COMMANDS:
        print(f"用法: python launcher.py [{'|'.join(COMMANDS)}]")
        sys.exit(1)
    sys.exit(COMMANDS[cmd]())
