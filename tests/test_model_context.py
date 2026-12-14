import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import Request

from app.models import models_config as models
from app.memory import session_io


@pytest.fixture
def model_store(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "MODELS_FILE", tmp_path / "models.json")
    monkeypatch.setattr(models, "_models_cache", {"mtime": None, "data": None})
    monkeypatch.setattr(models, "notify_config_change", lambda *args: None)
    models.save_models({"providers": {"ark": {"base_url": "https://ark.cn-beijing.volces.com/api/plan/v3"}},
                        "models": [{"id": "custom/seed", "provider": "ark", "model": "doubao-seed-2.1-pro",
                                    "max_tokens": 12345, "reasoning": True, "top_p": 0.7}],
                        "default_model": "custom/seed"})
    return SimpleNamespace(_active_model=lambda: "custom/seed", max_context_tokens=60000)


def test_ark_plan_alias_uses_documented_window(model_store):
    assert session_io._model_context_window("custom/seed") == 1024000
    assert session_io.effective_context_budget(model_store) == 921600


def test_context_settings_roundtrip_preserves_model_and_connection(model_store):
    before = models.load_models()
    updated = models.upsert_model({"id": "custom/seed", "context_window": 500000, "context_ratio": 0.95})
    saved = models.load_models()["models"][0]
    assert saved["context_window"] == 500000
    assert saved["context_ratio"] == 0.95
    for key in ("id", "provider", "model", "max_tokens", "reasoning", "top_p"):
        assert saved[key] == before["models"][0][key]
    assert updated["providers"] == before["providers"]
    assert session_io.effective_context_budget(model_store) == 475000
    models.upsert_model({"id": "custom/seed", "context_window": None, "context_ratio": None})
    assert session_io.effective_context_budget(model_store) == 921600


@pytest.mark.parametrize("field,value", [("context_window", 0), ("context_window", -1),
    ("context_window", True), ("context_window", 2000.5), ("context_window", "500000"),
    ("context_ratio", 0), ("context_ratio", 1.1), ("context_ratio", True), ("context_ratio", "0.9")])
def test_invalid_context_settings_do_not_write(model_store, field, value):
    before = models.MODELS_FILE.read_bytes()
    with pytest.raises(ValueError):
        models.upsert_model({"id": "custom/seed", field: value})
    assert models.MODELS_FILE.read_bytes() == before


def test_connection_edit_keeps_existing_model_context(model_store):
    models.upsert_model({"id": "custom/seed", "context_window": 500000, "context_ratio": 0.95})
    # Existing connection model IDs use provider/model; retain that ID here.
    data = models.load_models()
    data["models"][0]["id"] = "ark/doubao-seed-2.1-pro"
    models.save_models(data)
    models.upsert_connection({"id": "ark", "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
                              "models": ["doubao-seed-2.1-pro"]})
    saved = models.load_models()["models"][0]
    assert saved["context_window"] == 500000 and saved["context_ratio"] == 0.95
    assert saved["max_tokens"] == 12345


def test_small_model_window_is_never_raised_by_a_global_floor(model_store):
    models.upsert_model({"id": "custom/seed", "context_window": 4096})
    assert session_io.effective_context_budget(model_store) == 3686


def test_catalog_looks_up_the_real_model_name_not_the_local_alias(model_store, monkeypatch):
    seen = []
    monkeypatch.setattr(models, "_catalog_context_window", lambda model: seen.append(model) or 128000)
    models.upsert_model({"id": "custom/seed", "model": "real-upstream-model"})
    assert session_io.effective_context_budget(model_store) == 115200
    assert seen == ["real-upstream-model"]


def test_unknown_model_keeps_configured_fallback(model_store, monkeypatch):
    monkeypatch.setattr(models, "_catalog_context_window", lambda model: None)
    assert session_io.effective_context_budget(model_store, "unknown") == 60000


def test_local_context_follows_actual_launch_window(model_store):
    data = models.load_models()
    data["providers"]["ark"].update(type="local", context_window=8192)
    models.save_models(data)
    assert session_io.effective_context_budget(model_store) == 7372
    models.upsert_model({"id": "custom/seed", "context_window": 500000})
    assert session_io.effective_context_budget(model_store) == 7372
    models.upsert_model({"id": "custom/seed", "context_window": 4096})
    assert session_io.effective_context_budget(model_store) == 3686


def test_invalid_context_api_returns_400_without_writing(model_store):
    from app.api.models import handle_models_config_post
    request = Request({"type": "http", "method": "POST", "path": "/api/models-config", "headers": []})
    request._body = json.dumps({"model": {"id": "custom/seed", "context_window": -1}}).encode()
    before = models.MODELS_FILE.read_bytes()
    response = asyncio.run(handle_models_config_post(request, ctx=SimpleNamespace(
        agent=model_store, ensure_agent=lambda: None)))
    assert response.status_code == 400
    assert models.MODELS_FILE.read_bytes() == before


def test_model_config_api_returns_detected_window_and_budget(model_store):
    from app.api.models import handle_models_config_get
    request = Request({"type": "http", "method": "GET", "path": "/api/models-config", "headers": []})
    response = asyncio.run(handle_models_config_get(request, ctx=SimpleNamespace(
        agent=model_store, ensure_agent=lambda: None)))
    entry = json.loads(response.body)["data"]["models"][0]
    assert entry["detected_context_window"] == 1024000
    assert entry["effective_context_tokens"] == 921600


def test_saving_context_api_preserves_default_and_returns_current_budget(model_store):
    from app.api.models import handle_models_config_post
    request = Request({"type": "http", "method": "POST", "path": "/api/models-config", "headers": []})
    request._body = json.dumps({"model": {"id": "custom/seed", "context_window": 500000,
                                         "context_ratio": 0.95}}).encode()
    model_store.router = None
    response = asyncio.run(handle_models_config_post(request, ctx=SimpleNamespace(
        agent=model_store, ensure_agent=lambda: None)))
    assert response.status_code == 200
    data = json.loads(response.body)["data"]
    assert data["default_model"] == "custom/seed"
    assert data["models"][0]["effective_context_tokens"] == 475000
    assert data["models"][0]["max_tokens"] == 12345


def test_under_model_budget_keeps_long_history(model_store, monkeypatch):
    reset = AsyncMock()
    monkeypatch.setattr(session_io, "_context_reset", reset)
    messages = [{"role": "user", "content": "中" * 100000}]
    assert asyncio.run(session_io.maybe_compress_budget(model_store, SimpleNamespace(), messages)) == messages
    reset.assert_not_awaited()


def test_context_stats_use_requested_model(model_store, monkeypatch):
    from app.api.observability import handle_context_stats
    request = Request({"type": "http", "method": "GET", "path": "/api/context/stats",
                       "query_string": b"thread_id=sample&model=custom%2Fseed", "headers": []})
    model_store.sessions = {}
    model_store._active_model = lambda: "different-model"
    response = asyncio.run(handle_context_stats(request, ctx=SimpleNamespace(agent=model_store)))
    assert json.loads(response.body)["data"]["budget"] == 921600


def test_connection_edit_preserves_existing_model_id_and_default(model_store):
    data = models.upsert_connection({"id": "ark", "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
                                     "models": ["doubao-seed-2.1-pro"]})
    assert data["models"][0]["id"] == "custom/seed"
    assert data["default_model"] == "custom/seed"


def test_new_model_cannot_silently_ignore_a_different_key_or_protocol(model_store):
    data = models.load_models()
    data["providers"]["ark"].update({"api_key": "original", "wire_api": "chat"})
    models.save_models(data)
    before = models.load_models()
    base = "https://ark.cn-beijing.volces.com/api/plan/v3"
    with pytest.raises(ValueError, match="已有连接"):
        models.upsert_model({"id": "custom/new", "base_url": base, "model": "new", "api_key": "different"})
    with pytest.raises(ValueError, match="已有连接"):
        models.upsert_model({"id": "custom/new", "base_url": base, "model": "new", "wire_api": "responses"})
    assert models.load_models() == before


def test_same_host_different_base_url_never_reuses_wrong_connection(model_store):
    models.upsert_provider({"id": "api-x-com", "name": "X", "base_url": "https://api.x.com/v1", "api_key": "old"})
    before = models.load_models()
    with pytest.raises(ValueError, match="不同地址"):
        models.upsert_model({"id": "api-x-com/new", "base_url": "https://api.x.com/v2", "model": "new"})
    assert models.load_models() == before
