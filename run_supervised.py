# -*- coding: utf-8 -*-
"""后端监督启动器：把 start_with_integrations.py 作为子进程运行，
意外退出时按退避自动重启；稳定运行后重置计数。

用法：
    .venv\\Scripts\\python.exe run_supervised.py
设 SA_NO_SUPERVISE=1 可关闭监督（直接运行一次不重启）。
"""
import os
import sys
import time
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = ROOT / ".venv" / "Scripts" / "python.exe"
ENTRY = "start_with_integrations.py"
MAX_FAST_RESTARTS = 5
STABLE_AFTER = 600  # 连续运行 10 分钟视为稳定，重启计数清零


def spawn():
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        [str(PY), ENTRY],
        cwd=str(ROOT),
        creationflags=flags,
    )


def main():
    if os.environ.get("SA_NO_SUPERVISE") == "1":
        rc = spawn().wait()
        return rc
    restarts = 0
    while True:
        proc = spawn()
        t0 = time.time()
        rc = proc.wait()
        ran = time.time() - t0
        if ran >= STABLE_AFTER:
            restarts = 0  # 长期稳定后清零，给足后续容错
        restarts += 1
        if restarts > MAX_FAST_RESTARTS:
            print(f"[supervise] 连续 {restarts} 次快速退出（最后 rc={rc}），停止自动重启；"
                  "请检查 data/crash.log 与 data/logs/server.out", flush=True)
            return rc
        backoff = min(30, 5 * restarts)
        print(f"[supervise] 后端退出 rc={rc}，已运行 {ran:.0f}s，{backoff}s 后第 {restarts} 次重启",
              flush=True)
        time.sleep(backoff)


if __name__ == "__main__":
    sys.exit(main())
