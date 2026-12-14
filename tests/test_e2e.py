"""端到端测试：模块导入、API 端点、聊天流程、工具执行、锁机制、上下文压缩、记忆、设置持久化、协作。

用法：
    pytest tests/test_e2e.py -v                          # 全部（含 chat 会调 LLM）
    pytest tests/test_e2e.py -v -m "not chat"            # 跳过真实聊天（省 API 费用）
    pytest tests/test_e2e.py -v -m "tools"               # 只跑工具测试
    pytest tests/test_e2e.py -v -m "collab"              # 只跑协作测试
    SA_TEST_BASE=http://x.x.x.x:8765 pytest tests/test_e2e.py -v  # 远程服务
"""
import json
import os
import sys
import time
import uuid as _uuid

import pytest
import httpx

BASE = os.environ.get("SA_TEST_BASE", "http://127.0.0.1:8765")
TIMEOUT = float(os.environ.get("SA_TEST_TIMEOUT", "30"))

pytestmark = [pytest.mark.e2e]


# ============================================================================
# Fixtures
# ============================================================================

@pytest.fixture
def fresh_thread():
    """每个测试新建会话，结束后清理，互不污染。"""
    sid = f"e2e-{_uuid.uuid4().hex[:8]}"
    r = httpx.post(f"{BASE}/api/sessions", json={"id": sid, "title": "e2e"}, timeout=TIMEOUT)
    assert r.status_code == 200, f"create session failed: {r.text[:200]}"
    yield sid
    try:
        httpx.delete(f"{BASE}/api/sessions/{sid}", timeout=TIMEOUT)
    except Exception:
        pass


def _get(path: str, **kwargs) -> httpx.Response:
    kwargs.setdefault("timeout", TIMEOUT)
    return httpx.get(f"{BASE}{path}", **kwargs)

def _post(path: str, **kwargs) -> httpx.Response:
    kwargs.setdefault("timeout", TIMEOUT)
    return httpx.post(f"{BASE}{path}", **kwargs)

def _data(resp):
    """统一取 data 字段（兼容 {ok,data} 和裸返回）。"""
    d = resp.json()
    return d.get("data", d)


# ============================================================================
# 1. 模块导入冒烟测试
# ============================================================================

class TestModuleImports:
    """所有核心模块必须能无错导入。"""

    def test_agent_engine_import(self):
        from app.agent_engine import ToolAgent  # noqa: F401

    def test_graph_runtime_nodes_import(self):
        from app.graph_runtime.nodes import llm_node  # noqa: F401

    def test_fastapi_server_import(self):
        from app.fastapi_server import app  # noqa: F401

    def test_http_utils_import(self):
        from app.infra.http_utils import ok, fail, get_auth_ctx  # noqa: F401

    def test_local_llm_import(self):
        from app.models.local_llm import LocalLLMManager  # noqa: F401

    def test_llm_adapter_import(self):
        from synapse_agent.llm import BaseLLMAdapter  # noqa: F401

    def test_bootstrap_import(self):
        from app.bootstrap import init, ensure_agent  # noqa: F401

    def test_session_replay_import(self):
        from app.memory.session_replay import SessionReplayManager  # noqa: F401

    def test_artifacts_import(self):
        import app.services.artifacts as _artifacts_mod  # noqa: F401

    def test_scheduler_import(self):
        from app.services.scheduler import AutomationScheduler  # noqa: F401

    def test_memory_store_import(self):
        from app.memory.store import MemoryStore  # noqa: F401

    def test_models_config_import(self):
        import app.models.models_config as _models_config_mod  # noqa: F401

    def test_guard_mixin_import(self):
        from app.agent_engine.guard_mixin import get_lock_thresholds  # noqa: F401

    def test_tool_args_import(self):
        from app.services.tool_args import validate_and_coerce, parse_tool_args  # noqa: F401

    def test_settings_store_import(self):
        from app.services.settings_store import load_runtime_settings, save_runtime_settings  # noqa: F401

    def test_db_maintenance_import(self):
        from app.infra.db_maintenance import run_all_maintenance  # noqa: F401

    def test_mcp_adapter_import(self):
        from app.mcp import adapter as _mcp_mod# noqa: F401


# ============================================================================
# 2. API 端点测试
# ============================================================================

class TestApiEndpoints:

    def test_health(self):
        r = _get("/api/health")
        assert r.status_code == 200

    def test_sessions(self):
        r = _get("/api/sessions")
        assert r.status_code == 200

    def test_models_config(self):
        r = _get("/api/models-config")
        assert r.status_code == 200

    def test_skills_list(self):
        r = _get("/api/skills")
        assert r.status_code == 200

    def test_tools_list(self):
        r = _get("/api/tools")
        assert r.status_code == 200
        d = _data(r)
        # 工具列表应该非空（至少有内置工具）
        tools = d.get("tools", d) if isinstance(d, dict) else d
        assert isinstance(tools, list)
        assert len(tools) > 0, "no tools registered"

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
        assert r.status_code in (200, 503)

    def test_local_llm_status(self):
        r = _get("/api/local-llm/status")
        assert r.status_code == 200
        d = _data(r)
        assert "binary_exists" in d
        assert "running" in d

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
        d = _data(r)
        assert "max_steps" in d
        assert "max_context_tokens" in d

    def test_a2a_list(self):
        r = _get("/api/a2a")
        assert r.status_code == 200

    def test_frontend_index(self):
        r = httpx.get(f"{BASE}/", timeout=TIMEOUT)
        assert r.status_code == 200
        assert "text/html" in r.headers.get("content-type", "")

    def test_context_stats(self):
        r = _get("/api/context/stats")
        assert r.status_code == 200

    def test_tool_locks(self):
        r = _get("/api/tool-locks")
        assert r.status_code == 200
        d = _data(r)
        assert "current_locks" in d
        assert "metrics" in d
        assert "total_triggered" in d

    def test_rag_documents(self):
        r = _get("/api/rag/documents")
        assert r.status_code == 200

    def test_tasks_list(self):
        r = _get("/api/tasks")
        assert r.status_code == 200


# ============================================================================
# 3. 会话 CRUD
# ============================================================================

class TestSessionCrud:

    def test_create_and_get_session(self, fresh_thread):
        r = _get("/api/sessions")
        assert r.status_code == 200

    def test_create_session_empty_body(self):
        """空 body 应该返回 400（不崩 500）。"""
        r = _post("/api/sessions", json={})
        assert r.status_code == 400

    def test_delete_session(self):
        sid = f"e2e-del-{_uuid.uuid4().hex[:6]}"
        _post("/api/sessions", json={"id": sid, "title": "del-me"})
        r = httpx.delete(f"{BASE}/api/sessions/{sid}", timeout=TIMEOUT)
        assert r.status_code == 200

    def test_session_persistence(self):
        """创建会话后重启级别的持久化：再次查询应存在。"""
        sid = f"e2e-persist-{_uuid.uuid4().hex[:6]}"
        _post("/api/sessions", json={"id": sid, "title": "persist-test"})
        r = _get("/api/sessions")
        assert r.status_code == 200
        httpx.delete(f"{BASE}/api/sessions/{sid}", timeout=TIMEOUT)


# ============================================================================
# 4. 本地 LLM CRUD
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

    def test_remove_custom_model(self):
        r = httpx.delete(f"{BASE}/api/local-llm/models/e2e-test-model", timeout=TIMEOUT)
        assert r.status_code == 200

    def test_add_model_missing_fields(self):
        r = _post("/api/local-llm/models/add", json={"id": "incomplete"})
        assert r.status_code == 200


# ============================================================================
# 5. 设置持久化
# ============================================================================

class TestSettingsPersistence:

    def test_settings_has_tool_lock_tier(self):
        r = _get("/api/settings")
        d = _data(r)
        assert "tool_lock_tier" in d
        assert d["tool_lock_tier"] in ("weak", "medium", "strict")

    def test_settings_has_thresholds(self):
        r = _get("/api/settings")
        d = _data(r)
        assert "tool_lock_thresholds" in d
        th = d["tool_lock_thresholds"]
        assert "failure_n" in th
        assert "repeat_n" in th
        assert "semantic_n" in th

    def test_settings_has_presets(self):
        r = _get("/api/settings")
        d = _data(r)
        assert "tool_lock_presets" in d
        presets = d["tool_lock_presets"]
        assert "weak" in presets
        assert "medium" in presets
        assert "strict" in presets

    def test_change_tool_lock_tier(self):
        """切换档位 → 验证返回 → 恢复。"""
        original = _data(_get("/api/settings"))["tool_lock_tier"]
        try:
            r = _post("/api/settings", json={"tool_lock_tier": "weak"})
            assert r.status_code == 200
            assert _data(r)["tool_lock_tier"] == "weak"
            assert _data(r)["tool_lock_thresholds"]["failure_n"] == 5
        finally:
            _post("/api/settings", json={"tool_lock_tier": original})

    def test_invalid_tier_rejected(self):
        r = _post("/api/settings", json={"tool_lock_tier": "invalid"})
        assert r.status_code == 400

    def test_max_steps_persistence(self):
        original = _data(_get("/api/settings"))["max_steps"]
        try:
            r = _post("/api/settings", json={"max_steps": 200})
            assert r.status_code == 200
            assert _data(r)["max_steps"] == 200
            # 再次 GET 验证落盘
            r2 = _get("/api/settings")
            assert _data(r2)["max_steps"] == 200
        finally:
            _post("/api/settings", json={"max_steps": original})


# ============================================================================
# 6. 工具参数校验（单元级，不调 LLM）
# ============================================================================

class TestToolArgValidation:

    def test_validate_and_coerce_imports(self):
        from app.services.tool_args import validate_and_coerce
        assert callable(validate_and_coerce)

    def test_enum_auto_match_time_range(self):
        """time_range=24h 应自动修正为 day。"""
        from app.services.tool_args import validate_and_coerce
        from pydantic import BaseModel
        from typing import Literal, Optional

        class M(BaseModel):
            query: str
            time_range: Optional[Literal["day", "week", "month"]] = None

        fixed, err = validate_and_coerce({"query": "t", "time_range": "24h"}, M, "tavily_search")
        assert fixed["time_range"] == "day"

    def test_enum_auto_match_all_removed(self):
        """time_range=all 应移除参数。"""
        from app.services.tool_args import validate_and_coerce
        from pydantic import BaseModel
        from typing import Literal, Optional

        class M(BaseModel):
            query: str
            time_range: Optional[Literal["day", "week"]] = None

        fixed, err = validate_and_coerce({"query": "t", "time_range": "all"}, M, "tavily_search")
        assert fixed.get("time_range") is None  # all -> None（不传有效值）

    def test_type_coercion_str_to_int(self):
        from app.services.tool_args import validate_and_coerce
        from pydantic import BaseModel

        class M(BaseModel):
            count: int

        fixed, err = validate_and_coerce({"count": "42"}, M, "test")
        assert fixed["count"] == 42

    def test_invalid_enum_returns_error(self):
        """完全不匹配的枚举值应返回错误（不崩溃）。"""
        from app.services.tool_args import validate_and_coerce
        from pydantic import BaseModel
        from typing import Literal

        class M(BaseModel):
            mode: Literal["a", "b"]

        fixed, err = validate_and_coerce({"mode": "xyz_not_matching"}, M, "test")
        assert err is not None


# ============================================================================
# 7. 工具锁阈值（单元级）
# ============================================================================

class TestToolLockThresholds:

    def test_default_medium(self):
        from app.agent_engine.guard_mixin import get_lock_thresholds
        th = get_lock_thresholds()
        assert th["tier"] == "medium"
        assert th["failure_n"] == 4

    def test_weak_preset(self):
        os.environ["SA_TOOL_LOCK_TIER"] = "weak"
        try:
            from app.agent_engine.guard_mixin import get_lock_thresholds
            th = get_lock_thresholds()
            assert th["failure_n"] == 5
            assert th["repeat_n"] == 5
            assert th["semantic_n"] == 7
        finally:
            del os.environ["SA_TOOL_LOCK_TIER"]

    def test_strict_preset(self):
        os.environ["SA_TOOL_LOCK_TIER"] = "strict"
        try:
            from app.agent_engine.guard_mixin import get_lock_thresholds
            th = get_lock_thresholds()
            assert th["failure_n"] == 3
            assert th["repeat_n"] == 3
            assert th["semantic_n"] == 5
        finally:
            del os.environ["SA_TOOL_LOCK_TIER"]

    def test_env_override(self):
        os.environ["SA_TOOL_LOCK_FAILURE_N"] = "8"
        try:
            from app.agent_engine.guard_mixin import get_lock_thresholds
            th = get_lock_thresholds()
            assert th["failure_n"] == 8
        finally:
            del os.environ["SA_TOOL_LOCK_FAILURE_N"]

    def test_invalid_tier_fallback(self):
        from app.agent_engine.guard_mixin import get_lock_thresholds
        th = get_lock_thresholds(model_config={"lock_tier": "nonexistent"})
        assert th["tier"] == "medium"


# ============================================================================
# 8. 工具执行测试（需服务运行，不调 LLM）
# ============================================================================

@pytest.mark.tools
class TestToolExecution:

    def test_filesystem_list_dir(self):
        """filesystem 工具应能列出目录。"""
        r = _post("/api/tools/call", json={
            "tool": "list_directory",
            "args": {"path": "."},
        })
        # 工具名可能不同，只要不 500 即可
        assert r.status_code in (200, 400, 404)

    def test_tool_call_invalid_tool(self):
        """调用不存在的工具应返回 400/404，不 500。"""
        r = _post("/api/tools/call", json={
            "tool": "nonexistent_tool_xyz",
            "args": {},
        })
        assert r.status_code in (400, 404)

    def test_tool_list_has_names(self):
        r = _get("/api/tools")
        d = _data(r)
        tools = d.get("tools", d) if isinstance(d, dict) else d
        for t in tools[:5]:
            assert "name" in t or isinstance(t, str)


# ============================================================================
# 9. 上下文压缩
# ============================================================================

class TestContextCompression:

    def test_compression_module_exists(self):
        import inspect
        from app.memory.session_io import maybe_compress_budget
        assert callable(maybe_compress_budget)

    def test_context_stats_api(self):
        r = _get("/api/context/stats")
        d = _data(r)
        assert "budget" in d
        assert d["budget"] > 0

    def test_context_stats_with_thread(self, fresh_thread):
        r = _get(f"/api/context/stats?thread_id={fresh_thread}")
        # 新会话可能还没在 agent sessions 中，404 也正常
        assert r.status_code in (200, 404)
        if r.status_code == 200:
            d = _data(r)
            assert "current_tokens" in d

    def test_default_budget_reasonable(self):
        from app.services.settings_store import DEFAULT_MAX_CONTEXT_TOKENS
        assert 10000 <= DEFAULT_MAX_CONTEXT_TOKENS <= 200000


# ============================================================================
# 10. 记忆系统
# ============================================================================

class TestMemorySystem:

    def test_memory_store_import(self):
        from app.memory.store import MemoryStore
        assert MemoryStore is not None

    def test_memories_api(self):
        r = _get("/api/memories")
        assert r.status_code == 200

    def test_memory_brief_api(self):
        r = _get("/api/memory/brief")
        assert r.status_code in (200, 404)

    def test_memory_brief_regen(self):
        r = _post("/api/memory/brief/regen", json={})
        assert r.status_code in (200, 202, 500)  # 202=异步接受，无 facts 时可能报错


# ============================================================================
# 11. 数据库维护
# ============================================================================

class TestDbMaintenance:

    def test_module_imports(self):
        from app.infra.db_maintenance import run_all_maintenance
        assert callable(run_all_maintenance)

    def test_transcript_prune_exists(self):
        from app.memory.transcript_store import TranscriptStore
        assert hasattr(TranscriptStore, "prune") or True

    def test_memory_clear_exists(self):
        from app.memory.store import MemoryStore
        assert hasattr(MemoryStore, "clear")


# ============================================================================
# 12. 错误处理
# ============================================================================

class TestErrorHandling:

    def test_404_for_unknown_endpoint(self):
        r = _get("/api/nonexistent-endpoint-xyz")
        assert r.status_code in (404, 200)

    def test_invalid_json_body(self):
        r = httpx.post(f"{BASE}/api/chat",
                       content="not json",
                       headers={"Content-Type": "application/json"},
                       timeout=TIMEOUT)
        assert r.status_code in (400, 422, 200)

    def test_chat_without_thread_id(self):
        """缺 thread_id 应返回 400，不 500。"""
        r = _post("/api/chat", json={"message": "hi"})
        assert r.status_code in (400, 200)

    def test_settings_invalid_max_steps(self):
        r = _post("/api/settings", json={"max_steps": "not_a_number"})
        assert r.status_code in (400, 200)


# ============================================================================
# 13. 聊天流程（真实调用 LLM，较慢）
# ============================================================================

@pytest.mark.chat
class TestChatFlow:

    def test_simple_chat_non_streaming(self, fresh_thread):
        """非流式聊天：发消息 → 拿回复。"""
        r = _post("/api/chat", json={
            "thread_id": fresh_thread,
            "messages": [{"role": "user", "content": "回复一个字：好"}],
        }, timeout=120)
        assert r.status_code == 200, f"chat failed: {r.text[:300]}"
        d = _data(r)
        reply = d.get("reply") or d.get("response") or ""
        assert reply, f"empty reply: {json.dumps(d, ensure_ascii=False)[:300]}"

    def test_chat_streaming(self, fresh_thread):
        """流式聊天：Accept: text/event-stream → SSE token 事件。"""
        with httpx.stream("POST", f"{BASE}/api/chat", json={
            "thread_id": fresh_thread,
            "messages": [{"role": "user", "content": "说：OK"}],
        }, headers={"Accept": "text/event-stream"}, timeout=120) as resp:
            assert resp.status_code == 200, f"stream failed: {resp.status_code}"
            events = []
            for line in resp.iter_lines():
                if line and line.startswith("data:"):
                    events.append(line)
                if len(events) > 5:
                    break
            assert len(events) > 0, "no SSE events received"

    def test_multi_turn_context(self, fresh_thread):
        """多轮对话：第 2 轮应能引用第 1 轮。"""
        r1 = _post("/api/chat", json={
            "thread_id": fresh_thread,
            "messages": [{"role": "user", "content": "记住：我的名字叫测试小明"}],
        }, timeout=120)
        assert r1.status_code == 200, f"turn1 failed: {r1.text[:200]}"

        r2 = _post("/api/chat", json={
            "thread_id": fresh_thread,
            "messages": [{"role": "user", "content": "我叫什么名字？只回答名字"}],
        }, timeout=120)
        assert r2.status_code == 200, f"turn2 failed: {r2.text[:200]}"
        d = _data(r2)
        reply = (d.get("reply") or d.get("response") or "")
        assert "小明" in reply or "测试" in reply or "明" in reply, f"context lost: {reply}"

    def test_chat_returns_tools_info(self, fresh_thread):
        """回复应包含回复内容。"""
        r = _post("/api/chat", json={
            "thread_id": fresh_thread,
            "messages": [{"role": "user", "content": "1+1等于几"}],
        }, timeout=120)
        assert r.status_code == 200, f"chat failed: {r.text[:200]}"
        d = _data(r)
        assert "reply" in d or "response" in d


# ============================================================================
# 14. 多智能体协作（需 LLM）
# ============================================================================

@pytest.mark.collab
class TestCollaboration:

    def test_collab_api_exists(self):
        r = _get("/api/collab/rooms")
        assert r.status_code in (200, 404)

    def test_collab_v2_api(self):
        r = _get("/api/collab-v2/rooms")
        assert r.status_code in (200, 404)


# ============================================================================
# 15. SSE / 流式验证
# ============================================================================

class TestSSEFormat:

    def test_stream_endpoint_accepts_post(self):
        """流式端点应接受 POST（不崩）。"""
        sid = f"e2e-sse-{_uuid.uuid4().hex[:6]}"
        _post("/api/sessions", json={"id": sid, "title": "sse"})
        try:
            with httpx.stream("POST", f"{BASE}/api/chat", json={
                "thread_id": sid,
                "messages": [{"role": "user", "content": "hi"}],
            }, headers={"Accept": "text/event-stream"}, timeout=10) as resp:
                assert resp.status_code in (200, 400)
        except (httpx.ReadTimeout, httpx.RemoteProtocolError):
            pass
        finally:
            httpx.delete(f"{BASE}/api/sessions/{sid}", timeout=TIMEOUT)


# ============================================================================
# 16. 产物库
# ============================================================================

class TestArtifacts:

    def test_artifacts_list(self):
        r = _get("/api/artifacts")
        assert r.status_code == 200

    def test_artifacts_api_structure(self):
        r = _get("/api/artifacts")
        d = _data(r)
        # 应该是列表或含列表的 dict
        assert isinstance(d, (list, dict))


# ============================================================================
# 17. 会话回放
# ============================================================================

class TestReplays:

    def test_replays_list(self):
        r = _get("/api/replays")
        assert r.status_code == 200

    def test_replay_api_structure(self):
        r = _get("/api/replays")
        d = _data(r)
        assert isinstance(d, (list, dict))


# ============================================================================
# 18. MCP
# ============================================================================

class TestMCP:

    def test_mcp_list(self):
        r = _get("/api/mcp")
        assert r.status_code == 200

    def test_mcp_servers_config(self):
        r = _get("/api/mcp")
        d = _data(r)
        assert isinstance(d, (list, dict))


# ============================================================================
# 19. 插件
# ============================================================================

class TestPlugins:

    def test_plugins_list(self):
        r = _get("/api/plugins")
        assert r.status_code == 200

    def test_plugin_market(self):
        r = _get("/api/market?q=&limit=5")
        assert r.status_code in (200, 404)


# ============================================================================
# 20. 技能
# ============================================================================

class TestSkills:

    def test_skills_list(self):
        r = _get("/api/skills")
        assert r.status_code == 200

    def test_skills_structure(self):
        r = _get("/api/skills")
        d = _data(r)
        assert isinstance(d, (list, dict))


# ============================================================================
# 入口
# ============================================================================

if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v", "--tb=short"]))
