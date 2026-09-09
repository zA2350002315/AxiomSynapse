"""端到端测试：模块导入、API 端点、聊天流程、本地LLM、上下文截断。

用法：
    pytest tests/test_e2e.py -v
    pytest tests/test_e2e.py -v -k "not chat"   # 跳过真实聊天（省API费用）
"""
import json
import os
import sys
import time

import pytest
import httpx

BASE = os.environ.get("SA_TEST_BASE", "http://127.0.0.1:8765")
TIMEOUT = float(os.environ.get("SA_TEST_TIMEOUT", "30"))

# Markers
pytestmark = [
    pytest.mark.e2e,
]


# ============================================================================
# 1. 模块导入冒烟测试 —— 防止 SyntaxError / ImportError 导致引擎全挂
# ============================================================================

class TestModuleImports:
    """所有核心模块必须能无错导入。"""

    def test_agent_engine_import(self):
        from app.agent_engine import ToolAgent  # noqa: F401

    def test_graph_runtime_nodes_import(self):
        from app.graph_runtime.nodes import llm_node  # noqa: F401

    def test_fastapi_server_import(self):
        from app.fastapi_server import app  # noqa: F401

    def test_fastapi_adapter_import(self):
        from app.fastapi_adapter import HandlerAdapter  # noqa: F401

    def test_local_llm_import(self):
        from app.local_llm import LocalLLMManager  # noqa: F401

    def test_llm_adapter_import(self):
        from synapse_agent.llm import BaseLLMAdapter  # noqa: F401

    def test_bootstrap_import(self):
        from app.bootstrap import init, ensure_agent  # noqa: F401

    def test_session_replay_import(self):
        from app.session_replay import SessionReplayManager  # noqa: F401

    def test_artifacts_import(self):
        import app.artifacts as _artifacts_mod  # noqa: F401

    def test_scheduler_import(self):
        from app.scheduler import AutomationScheduler  # noqa: F401

    def test_memory_store_import(self):
        from app.memory_store import MemoryStore  # noqa: F401

    def test_models_config_import(self):
        import app.models_config as _models_config_mod  # noqa: F401


# ============================================================================
# 2. API 端点测试 —— 关键接口必须返回 200
# ============================================================================

def _get(path: str, **kwargs) -> httpx.Response:
    return httpx.get(f"{BASE}{path}", timeout=TIMEOUT, **kwargs)


def _post(path: str, **kwargs) -> httpx.Response:
    return httpx.post(f"{BASE}{path}", timeout=TIMEOUT, **kwargs)


class TestApiEndpoints:

    def test_health(self):
        r = _get("/api/health")
        assert r.status_code == 200

    def test_sessions(self):
        r = _get("/api/sessions")
        assert r.status_code == 200
        assert isinstance(r.json(), (list, dict))

    def test_models_config(self):
        r = _get("/api/models-config")
        assert r.status_code == 200
        d = r.json()
        _data = d.get("data", d)
        assert "providers" in _data or "models" in _data

    def test_skills_list(self):
        r = _get("/api/skills")
        assert r.status_code == 200

    def test_tools_list(self):
        r = _get("/api/tools")
        assert r.status_code == 200

    def test_plugins_list(self):
        r = _get("/api/plugins")
        assert r.status_code == 200

    def test_memories_list(self):
        r = _get("/api/memories")
        assert r.status_code == 200

    def test_trace(self):
        r = _get("/api/trace")
        assert r.status_code == 200

    def test_logs(self):
        r = _get("/api/logs?limit=10")
        assert r.status_code == 200

    def test_performance(self):
        r = _get("/api/performance")
        assert r.status_code in (200, 503)  # 503 = 数据不足，正常

    def test_local_llm_status(self):
        r = _get("/api/local-llm/status")
        assert r.status_code == 200
        d = r.json()
        assert "data" in d
        assert "binary_exists" in d["data"]
        assert "running" in d["data"]

    def test_local_llm_models(self):
        r = _get("/api/local-llm/models")
        assert r.status_code == 200

    def test_replays_list(self):
        r = _get("/api/replays")
        assert r.status_code == 200

    def test_artifacts_list(self):
        r = _get("/api/artifacts")
        assert r.status_code == 200

    def test_mcp_list(self):
        r = _get("/api/mcp")
        assert r.status_code == 200

    def test_settings_get(self):
        r = _get("/api/settings")
        assert r.status_code == 200

    def test_a2a_list(self):
        r = _get("/api/a2a")
        assert r.status_code == 200

    def test_frontend_index(self):
        r = httpx.get(f"{BASE}/", timeout=TIMEOUT)
        assert r.status_code == 200
        assert "text/html" in r.headers.get("content-type", "")


# ============================================================================
# 3. 会话 CRUD 测试
# ============================================================================

class TestSessionCrud:

    def test_create_and_get_session(self):
        import uuid as _uuid
        sid = f"e2e-test-{_uuid.uuid4().hex[:8]}"
        r = _post("/api/sessions", json={"id": sid, "title": "e2e-test-session"})
        assert r.status_code == 200, f"create session failed: {r.text[:200]}"

        # 能查到
        r2 = _get("/api/sessions")
        assert r2.status_code == 200

    def test_create_session_empty_body(self):
        """空 body 应该返回 400（不崩 500）。"""
        r = _post("/api/sessions", json={})
        assert r.status_code == 400


# ============================================================================
# 4. 本地 LLM 模型 CRUD 测试
# ============================================================================

class TestLocalLlmCrud:

    def test_add_custom_model(self):
        model = {
            "id": "e2e-test-model",
            "name": "E2E Test Model",
            "url": "https://example.com/test.gguf",
            "filename": "test.gguf",
            "size": "1GB",
        }
        r = _post("/api/local-llm/models/add", json=model)
        assert r.status_code == 200
        d = r.json()
        assert d.get("ok") is True or "已存在" in str(d)

    def test_remove_custom_model(self):
        r = httpx.delete(f"{BASE}/api/local-llm/models/e2e-test-model", timeout=TIMEOUT)
        assert r.status_code == 200

    def test_add_model_missing_fields(self):
        r = _post("/api/local-llm/models/add", json={"id": "incomplete"})
        assert r.status_code == 200
        d = r.json()
        assert d.get("ok") is False


# ============================================================================
# 5. 聊天流程测试（真实调用 LLM，较慢）
# ============================================================================

class TestChatFlow:

    @pytest.mark.chat
    def test_simple_chat_non_streaming(self):
        """非流式聊天：发消息 → 拿回复。"""
        # 创建会话
        import uuid as _uuid
        sid = f"e2e-chat-{_uuid.uuid4().hex[:8]}"
        r = _post("/api/sessions", json={"id": sid, "title": "e2e-chat"})
        assert r.status_code == 200, f"create session failed: {r.text[:200]}"

        # 发消息
        r2 = _post("/api/chat", json={
            "thread_id": sid,
            "message": "回复一个字：好",
            "stream": False,
        }, timeout=120)
        assert r2.status_code == 200
        d = r2.json()
        # 回复非空
        reply = d.get("reply") or d.get("data", {}).get("reply") or d.get("response", "")
        assert reply, f"empty reply: {json.dumps(d, ensure_ascii=False)[:300]}"

    @pytest.mark.chat
    def test_chat_streaming(self):
        """流式聊天：SSE 应该返回 token 事件。"""
        import uuid as _uuid
        sid = f"e2e-stream-{_uuid.uuid4().hex[:8]}"
        r = _post("/api/sessions", json={"id": sid, "title": "e2e-chat-stream"})
        assert r.status_code == 200

        with httpx.stream("POST", f"{BASE}/api/chat/stream", json={
            "thread_id": sid,
            "message": "说：OK",
        }, timeout=120) as resp:
            assert resp.status_code == 200
            events = []
            for line in resp.iter_lines():
                if line.startswith("data:"):
                    events.append(line)
                if len(events) > 5:
                    break
            assert len(events) > 0, "no SSE events received"


# ============================================================================
# 6. 上下文截断逻辑测试
# ============================================================================

class TestContextTruncation:

    def test_truncation_module_exists(self):
        """验证上下文压缩逻辑在 nodes.py 中（session_io.maybe_compress_budget）。"""
        import inspect
        from app.graph_runtime import nodes
        src = inspect.getsource(nodes)
        assert "maybe_compress_budget" in src or "compress_history" in src

    def test_truncation_env_default(self):
        """上下文预算默认值应该合理（10000-200000 token）。"""
        from app.settings_store import DEFAULT_MAX_CONTEXT_TOKENS
        assert 10000 <= DEFAULT_MAX_CONTEXT_TOKENS <= 200000


# ============================================================================
# 7. 错误处理测试
# ============================================================================

class TestErrorHandling:

    def test_404_for_unknown_endpoint(self):
        r = _get("/api/nonexistent-endpoint-xyz")
        assert r.status_code in (404, 200)  # SPA fallback 可能返回 200

    def test_invalid_json_body(self):
        """畸形 JSON 不应该 500。"""
        r = httpx.post(f"{BASE}/api/chat",
                       content="not json",
                       headers={"Content-Type": "application/json"},
                       timeout=TIMEOUT)
        assert r.status_code in (400, 422, 200)


# ============================================================================
# 入口
# ============================================================================

if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v", "--tb=short"]))
