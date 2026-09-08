"""前端 e2e 回归测试（pytest 入口，包装 tests/e2e_run.js）。

依赖：
- 服务运行在 http://127.0.0.1:8765（未运行则 skip，不阻塞纯后端单测）
- Node + 已安装的 playwright chromium（复用 MCP 浏览器，零新增依赖）

运行：
    pytest tests/e2e_ui.py -q          # 单跑 e2e
    pytest -q                          # 全量（含 e2e）
"""
import subprocess
import os
import sys
import urllib.request
from pathlib import Path

import pytest

BASE = os.environ.get("E2E_BASE", "http://127.0.0.1:8765")  # 服务可绑非回环地址（SA_HOST），e2e 用 E2E_BASE 指向
ROOT = Path(__file__).resolve().parent.parent
RUN_JS = ROOT / "tests" / "e2e_run.js"


def _server_up() -> bool:
    try:
        with urllib.request.urlopen(f"{BASE}/", timeout=3) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _server_up(), reason=f"服务未运行（{BASE}），跳过 e2e；先启动 fastapi_server.py")
def test_frontend_e2e():
    """全量前端回归：气泡/轨迹/tab 可见性/会话删除/工具组开关/JS 错误。"""
    proc = subprocess.run(
        ["node", str(RUN_JS)],
        capture_output=True, text=True, timeout=180,
        cwd=str(ROOT),
        env={**os.environ, "E2E_BASE": BASE},  # JS 端 BASE 同步（与 skipif 检查一致）
    )
    print("\n" + (proc.stdout or "") + (proc.stderr or ""))
    assert proc.returncode == 0, f"e2e 失败（exit={proc.returncode}）"
