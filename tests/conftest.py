"""pytest 配置：测试结束后自动清理 e2e 测试数据。"""
import os
import pytest
import httpx

BASE = os.environ.get("SA_TEST_BASE", "http://127.0.0.1:8765")
TIMEOUT = float(os.environ.get("SA_TEST_TIMEOUT", "15"))


@pytest.fixture(autouse=True)
def _isolated_checkpoint(tmp_path, monkeypatch):
    """全局测试隔离：把默认 checkpoint 重定向到每测试独立的临时文件，
    避免 restore 读到跨模块/历次运行残留的同名线程（t1/t2…）造成污染。"""
    import app.agent_engine as _eng_mod
    monkeypatch.setattr(_eng_mod, "_DEFAULT_CHECKPOINT_DB", str(tmp_path / "ckpt.db"))
    # Runs now create recovery records too; isolate every default store from the live app.
    for name in ("TASK_DB", "ARTIFACTS_DB", "AUTOMATION_DB", "CHECKPOINT_DB", "LEDGER_DB",
                 "TRANSCRIPTS_DB", "MEMORY_PATH", "DURABLE_TASKS_DB", "SESSION_CHECKPOINTS_DB",
                 "ORCHESTRATION_HISTORY_DB"):
        monkeypatch.setenv("SA_" + name, str(tmp_path / (name.lower() + ".db")))
    from app import session_checkpoint, tasks, workers_mgr
    from app.config import get_config
    # 离线单测中的模拟 LLM 适配器通常返回空 usage，默认禁用每日额度拦截；
    # 额度专项测试（tests/test_limits.py）自行注入限额配置，不受影响。
    monkeypatch.setattr(get_config().security, "daily_token_limit", 0)
    monkeypatch.setattr(session_checkpoint, "_store", session_checkpoint.SessionCheckpointStore(
        str(tmp_path / "session_checkpoints.db")))
    monkeypatch.setattr(workers_mgr, "WORKERS_FILE", tmp_path / "workers.json")
    monkeypatch.setattr(tasks, "DB_PATH", tmp_path / "legacy_tasks.db")
    tasks._init(tasks.DB_PATH)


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
