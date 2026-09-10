"""pytest 配置：测试结束后自动清理 e2e 测试数据。"""
import os
import pytest
import httpx

BASE = os.environ.get("SA_TEST_BASE", "http://127.0.0.1:8765")
TIMEOUT = float(os.environ.get("SA_TEST_TIMEOUT", "15"))


@pytest.fixture(scope="session", autouse=True)
def cleanup_e2e_data():
    """会话级自动清理：所有测试跑完后删除 e2e- 前缀的会话和测试模型。"""
    yield  # 先跑测试

    # 测试结束后清理
    try:
        # 1. 清理所有 e2e- 前缀的会话
        r = httpx.get(f"{BASE}/api/sessions", timeout=TIMEOUT)
        if r.status_code == 200:
            sessions = r.json()
            if isinstance(sessions, dict):
                sessions = sessions.get("data", sessions).get("sessions", [])
            if isinstance(sessions, list):
                for s in sessions:
                    sid = s.get("id") if isinstance(s, dict) else str(s)
                    if sid and sid.startswith("e2e-"):
                        try:
                            httpx.delete(f"{BASE}/api/sessions/{sid}", timeout=TIMEOUT)
                        except Exception:
                            pass
    except Exception:
        pass

    try:
        # 2. 清理测试模型
        httpx.delete(f"{BASE}/api/local-llm/models/e2e-test-model", timeout=TIMEOUT)
    except Exception:
        pass

    try:
        # 3. 清理测试产物（如果有按 thread_id 关联的）
        r = httpx.get(f"{BASE}/api/artifacts", timeout=TIMEOUT)
        if r.status_code == 200:
            data = r.json()
            artifacts = data.get("data", data).get("artifacts", []) if isinstance(data, dict) else data
            if isinstance(artifacts, list):
                for art in artifacts:
                    tid = art.get("thread_id", "") if isinstance(art, dict) else ""
                    if tid.startswith("e2e-"):
                        aid = art.get("id")
                        if aid:
                            try:
                                httpx.delete(f"{BASE}/api/artifacts/{aid}", timeout=TIMEOUT)
                            except Exception:
                                pass
    except Exception:
        pass
