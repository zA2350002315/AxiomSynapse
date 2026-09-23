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
import re
import signal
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
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
        capture_output=True, text=True,
    )
    return str(pid) in result.stdout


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
        print(f"[launcher] 已在运行 (PID {pid})，如需重启请用 restart")
        return 0

    # 清理可能残留的旧进程（端口占用）
    import socket
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=1):
            print(f"[launcher] 端口 {PORT} 被占用，尝试清理...")
            # 用 netstat 找占用进程并杀掉
            result = subprocess.run(
                ["netstat", "-ano"], capture_output=True, text=True
            )
            for line in result.stdout.splitlines():
                if re.search(rf":{PORT}\s", line) and "LISTENING" in line:
                    parts = line.split()
                    old_pid = int(parts[-1])
                    try:
                        os.kill(old_pid, signal.SIGTERM)
                        print(f"[launcher] 已终止旧进程 PID {old_pid}")
                    except OSError:
                        pass
                    time.sleep(2)
                    break
    except OSError:
        pass  # 端口空闲，正常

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
        _kill_by_port()
        return 0

    if not _is_running(pid):
        print(f"[launcher] PID {pid} 未在运行，清理 PID 文件")
        PID_FILE.unlink(missing_ok=True)
        _kill_by_port()
        return 0

    print(f"[launcher] 停止 PID {pid}...")
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass

    # 等 5s 优雅退出
    for _ in range(10):
        if not _is_running(pid):
            break
        time.sleep(0.5)

    if _is_running(pid):
        print("[launcher] 优雅停止超时，强制终止")
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)

    PID_FILE.unlink(missing_ok=True)
    _kill_by_port()  # 兜底清理端口
    print("[launcher] 已停止")
    return 0


def _kill_by_port():
    """按端口查找并杀掉进程（兜底）。"""
    result = subprocess.run(["netstat", "-ano"], capture_output=True, text=True)
    killed = False
    for line in result.stdout.splitlines():
        if re.search(rf":{PORT}\s", line) and "LISTENING" in line:
            parts = line.split()
            pid = int(parts[-1])
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
            print(f"[launcher] 清理端口占用进程 PID {pid}")
            killed = True
    if killed:
        time.sleep(1)


def cmd_restart() -> int:
    cmd_stop()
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
