#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""axiom-synapse 服务生命周期管理（零依赖，纯标准库）。

用法::

    python scripts/serve.py start     停旧实例 → 预检配置 → 启动 → 等健康检查
    python scripts/serve.py stop      按 PID 文件停止（不再靠 netstat 猜）
    python scripts/serve.py restart   stop + start
    python scripts/serve.py run       前台运行（exec 替换自身：容器 / 终端用）
    python scripts/serve.py status    进程 / 端口 / 健康检查 / 最近日志
    python scripts/serve.py check     只跑配置预检，不启动

解决的既有痛点（此前每次重启都要手工走 5~6 步且易错）：

- **残留进程霸占 8765**：新进程抢不到端口就变僵尸。改为按 PID 文件停旧实例。
- **日志文件名每次现编**（``_srv_48c6b10.log`` / ``_srv_marketfix.log`` …）：固定到
  ``.run/server.log``，追加写、每次启动打分隔标记。
- **盲等 ``sleep 12``**：改为轮询健康检查，就绪即返回，失败则打印日志尾部。
- **配置缺失/损坏要等启动后才 500**：改为启动前预检并明确报错（models.json 的
  ``default_model`` 尤其关键——缺失且请求未指定 model 时 /api/chat 直接 400）。

注意：健康检查走本地回环，必须绕过系统代理（否则 127.0.0.1 也被送去代理）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
RUN_DIR = ROOT / ".run"
PID_FILE = RUN_DIR / "agent.pid"
LOG_FILE = RUN_DIR / "server.log"
PORT = int(os.environ.get("SA_PORT", "8765"))
BASE_URL = f"http://127.0.0.1:{PORT}"
HEALTH_PATH = "/api/health"          # 专职健康检查端点
_LEGACY_HEALTH_PATH = "/api/models"  # 回落：旧版本服务还没有 /api/health
START_TIMEOUT = float(os.environ.get("SA_START_TIMEOUT", "60"))

# 预检目标：(相对路径, 必需?, 可解析为 JSON?, 需含的顶层键)
_PRECHECK_FILES: List[Tuple[str, bool, bool, str]] = [
    ("models.json", True, True, "default_model"),
    ("runtime_settings.json", False, True, ""),
    ("mcp.json", False, True, ""),
]


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------

def _python() -> str:
    """优先用项目 venv 的解释器，回落当前解释器。"""
    for cand in (ROOT / ".venv" / "Scripts" / "python.exe",
                 ROOT / ".venv" / "bin" / "python"):
        if cand.exists():
            return str(cand)
    return sys.executable


def _read_pid() -> Optional[int]:
    try:
        raw = PID_FILE.read_text(encoding="utf-8").strip()
        return int(raw) if raw else None
    except Exception:  # noqa: BLE001 - PID 文件缺失/损坏即视为无实例
        return None


def _alive(pid: Optional[int]) -> bool:
    """跨平台进程存活判定（Windows 走 tasklist，POSIX 走 signal 0）。"""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            # 必须显式指定编码与错误处理：中文 Windows 的 tasklist 输出是 GBK，
            # 默认解码会在 subprocess 的读取线程里抛 UnicodeDecodeError——该异常
            # 发生在线程内，本函数的 try/except 拦不住（实测 status 直接崩）。
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=10).stdout
            return str(pid) in out
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _pid_by_port(port: int) -> Optional[int]:
    """按监听端口定位 PID（兜底：手工 exec 启动的实例没有 PID 文件）。"""
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=15).stdout
    except Exception:  # noqa: BLE001
        return None
    for line in out.splitlines():
        if f":{port}" in line and "LISTENING" in line.upper():
            parts = line.split()
            if parts:
                try:
                    return int(parts[-1])
                except ValueError:
                    continue
    return None


def _kill(pid: int) -> bool:
    if os.name == "nt":
        # 用 args list 调用，绕开 shell 对 /F 的转义问题
        cmd = ["taskkill", "/PID", str(pid), "/F"]
    else:
        cmd = ["kill", "-TERM", str(pid)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _http_ok(url: str, timeout: float = 3.0) -> bool:
    """本地回环探测（禁用代理，否则 127.0.0.1 也会被送去系统代理）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 500
    except Exception:  # noqa: BLE001 - 未就绪/连接拒绝都算不健康
        return False


def _healthy() -> bool:
    """就绪探测：优先专职 /api/health，不可用时回落 /api/models（兼容旧服务）。"""
    return (_http_ok(f"{BASE_URL}{HEALTH_PATH}")
            or _http_ok(f"{BASE_URL}{_LEGACY_HEALTH_PATH}"))


def _tail(path: Path, n: int = 12) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-n:])
    except Exception:  # noqa: BLE001
        return "(无日志)"


# --------------------------------------------------------------------------
# 配置预检
# --------------------------------------------------------------------------

def precheck() -> List[str]:
    """返回问题清单；空列表表示通过。"""
    problems: List[str] = []
    for rel, required, parseable, need_key in _PRECHECK_FILES:
        p = ROOT / rel
        if not p.exists():
            if required:
                problems.append(f"缺少必需配置 {rel}（可从 {rel}.example 复制后填写）")
            continue
        if not parseable:
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{rel} 解析失败：{type(exc).__name__}: {exc}")
            continue
        if need_key and not data.get(need_key):
            problems.append(
                f"{rel} 缺少 {need_key}：未设默认模型且请求未指定 model 时 /api/chat 会 400")
    return problems


# --------------------------------------------------------------------------
# 子命令
# --------------------------------------------------------------------------

def cmd_check() -> int:
    problems = precheck()
    if problems:
        print("配置预检未通过：")
        for p in problems:
            print(f"  ✗ {p}")
        return 1
    print("配置预检通过 ✓")
    return 0


def cmd_stop(quiet: bool = False) -> int:
    pid = _read_pid()
    # 无 PID 文件 / 进程已死 → 按端口兜底定位（手工 exec 起来的"野生"实例）
    if not pid or not _alive(pid):
        if not quiet and pid:
            print(f"PID {pid} 已不存在，改按端口定位")
        pid = _pid_by_port(PORT)
        if not pid:
            PID_FILE.unlink(missing_ok=True)
            if not quiet:
                print("未运行（无 PID 文件，端口也无监听）")
            return 0
        if not quiet:
            print(f"按端口 {PORT} 定位到 PID {pid}（非本脚本启动的实例）")
    ok = _kill(pid)
    # 给进程一点时间退出并释放端口
    for _ in range(25):
        if not _alive(pid):
            break
        time.sleep(0.2)
    PID_FILE.unlink(missing_ok=True)
    if not quiet:
        print(f"{'已停止' if ok else '停止命令返回非零'} PID {pid}")
    return 0 if ok else 1


def cmd_start() -> int:
    # 1) 先按 PID 文件停掉旧实例（根治"残留进程霸占端口"）
    if _read_pid():
        cmd_stop(quiet=True)

    # 2) 配置预检：问题的代价远小于启动后 500 才暴露
    problems = precheck()
    if problems:
        print("配置预检未通过，拒绝启动：")
        for p in problems:
            print(f"  ✗ {p}")
        return 1

    # 3) 端口被占且不是我们记录的实例 → 明确报错（否则新进程变僵尸）
    if _healthy():
        print(f"端口 {PORT} 已有服务在响应，但 PID 文件无记录。"
              f"请先手工确认（ netstat -ano | grep :{PORT} ）再启动。")
        return 1

    RUN_DIR.mkdir(parents=True, exist_ok=True)
    # 二进制追加：服务在中文 Windows 上输出 GBK 字节，若用 utf-8 文本句柄接收会
    # 抛 UnicodeDecodeError（写入侧崩溃）。这里只做字节落地，读取侧 errors="replace"。
    with LOG_FILE.open("ab") as log_fh:
        log_fh.write(f"\n===== start {time.strftime('%Y-%m-%d %H:%M:%S')} "
                     f"port={PORT} =====\n".encode("utf-8"))
        log_fh.flush()
        flags = 0
        if os.name == "nt":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(
            [_python(), "-u", "-m", "app.server"],
            cwd=str(ROOT), stdout=log_fh, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=flags, start_new_session=(os.name != "nt"))
    PID_FILE.write_text(str(proc.pid), encoding="utf-8")

    # 4) 轮询健康检查（替代盲等 sleep）
    deadline = time.time() + START_TIMEOUT
    t0 = time.time()
    healthy = False
    while time.time() < deadline:
        if _healthy():
            healthy = True
            break
        if not _alive(proc.pid):
            break  # 进程已退出，不必再等
        time.sleep(0.5)

    if healthy:
        print(f"✓ 已启动 PID {proc.pid}，{time.time() - t0:.1f}s 后健康检查通过 "
              f"（{BASE_URL}）")
        print(f"  日志：{LOG_FILE}")
        return 0
    print(f"✗ 启动失败（PID {proc.pid}，等待 {time.time() - t0:.1f}s）"
          f"{'' if _alive(proc.pid) else '，进程已退出'}")
    print("---- 日志尾部 ----")
    print(_tail(LOG_FILE, 25))
    return 1


def cmd_prepare() -> int:
    """只做启动前准备（停旧实例 + 配置预检），**不启动**服务。

    用于 Windows / 受限环境：这些场合下 spawn 出去的子进程常随父进程退出被回收，
    真正可靠的存活方式是 shell 级 exec（bash 内建，替换 shell 进程本身）::

        python scripts/serve.py prepare && exec .venv/Scripts/python.exe -u -m app.fastapi_server

    代价：此模式没有 PID 文件（PID 由 shell 决定，脚本无法预知）。但 ``status``
    会提示"端口有响应但无 PID"，``stop`` 会按端口兜底定位，功能不受影响。
    """
    if _read_pid():
        cmd_stop(quiet=True)
    else:
        p = _pid_by_port(PORT)
        if p:
            _kill(p)
            time.sleep(1)
    problems = precheck()
    if problems:
        print("配置预检未通过：")
        for x in problems:
            print(f"  ✗ {x}")
        return 1
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    print("准备就绪 ✓（旧实例已停 + 配置预检通过）")
    print("下一步：exec .venv/Scripts/python.exe -u -m app.fastapi_server")
    return 0


def cmd_run() -> int:
    """前台运行（不 spawn，exec 替换自身为服务进程）。

    两种启动模式的取舍：
    - ``start``：spawn 一个脱离控制台的子进程后立即返回。适合桌面双击 / systemd /
      Windows 计划任务——脚本退出后服务仍由操作系统托管。
    - ``run``：**exec 替换自身**，脚本进程直接变成服务进程，PID 不变。适合容器
      （前台 PID 1 语义，``docker stop`` 信号直达服务）、前台终端（Ctrl+C 即停），
      以及任何"由父进程托管生命周期"的场合——父进程一旦退出，服务随之结束。
    """
    if _read_pid():
        cmd_stop(quiet=True)
    problems = precheck()
    if problems:
        print("配置预检未通过，拒绝启动：")
        for p in problems:
            print(f"  ✗ {p}")
        return 1
    if _healthy():
        print(f"端口 {PORT} 已有服务在响应——请先停止它再运行。")
        return 1
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")  # exec 后 PID 不变
    py = _python()
    print(f"[serve] 前台运行 → exec {py} -u -m app.fastapi_server（PID {os.getpid()}）",
          flush=True)
    os.execv(py, [py, "-u", "-m", "app.server"])  # noqa: S606 - 有意的 exec 替换
    return 0  # 不可达


def cmd_status() -> int:
    pid = _read_pid()
    alive = _alive(pid)
    healthy = _healthy()
    print(f"PID 文件 : {PID_FILE} → {pid or '(无)'}")
    print(f"进程存活 : {'是' if alive else '否'}")
    print(f"端口 {PORT} : {'健康检查通过' if healthy else '无响应'}")
    if alive and not healthy:
        print("  ⚠ 进程在但接口无响应——可能仍在启动，或已卡死")
    if not alive and pid:
        print("  ⚠ PID 文件残留但进程不存在（上次可能是强杀）")
    if not pid and healthy:
        print("  ⚠ 端口有服务在响应，但没有 PID 文件——不是本脚本启动的实例"
              "（手工 exec / 旧进程）；start 会拒绝启动以免抢端口变僵尸，"
              "请先手工停掉它")
    print("---- 日志尾部 ----")
    print(_tail(LOG_FILE))
    return 0 if (alive and healthy) else 1


def main(argv: List[str]) -> int:
    cmd = (argv[1] if len(argv) > 1 else "status").lower()
    if cmd == "start":
        return cmd_start()
    if cmd == "stop":
        return cmd_stop()
    if cmd == "restart":
        cmd_stop(quiet=True)
        return cmd_start()
    if cmd == "run":
        return cmd_run()
    if cmd == "status":
        return cmd_status()
    if cmd == "prepare":
        return cmd_prepare()
    if cmd == "check":
        return cmd_check()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
