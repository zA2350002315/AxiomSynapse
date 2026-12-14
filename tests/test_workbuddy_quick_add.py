"""test_workbuddy_quick_add.py — WorkBuddy 式快速添加单模型（provider 留空自包含接入）验证。

三字段（URL / Key / 模型名）→ 后端按 host 自动生成/复用 provider：
- 首次：自动建 provider（host slug 命名）+ 模型挂靠
- 同 host 二次：复用已有 provider（不重复建，不覆盖已有 key）
- 显式 provider：行为与旧版一致
- 缺 URL：报错不落盘
"""
import pytest

from app.models import models_config as mc


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "MODELS_FILE", tmp_path / "models.json")
    mc._PROVIDER.clear() if hasattr(mc, "_PROVIDER") else None
    yield


def test_quick_add_creates_provider_from_host():
    d = mc.upsert_model({
        "id": "api-deepseek-com/deepseek-chat",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-test-1",
        "model": "deepseek-chat",
    })
    assert "api-deepseek-com" in d["providers"]
    p = d["providers"]["api-deepseek-com"]
    assert p["base_url"] == "https://api.deepseek.com/v1"
    assert p["api_key"] == "sk-test-1"
    m = next(x for x in d["models"] if x["id"] == "api-deepseek-com/deepseek-chat")
    assert m["provider"] == "api-deepseek-com"


def test_quick_add_same_host_reuses_provider():
    mc.upsert_model({
        "id": "api-deepseek-com/deepseek-chat",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-first",
        "model": "deepseek-chat",
    })
    # 同 host 第二个模型，不提供 key → 复用 provider 与已有 key
    d = mc.upsert_model({
        "id": "api-deepseek-com/deepseek-reasoner",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-reasoner",
    })
    assert len(d["providers"]) == 1
    assert len(d["models"]) == 2
    assert d["providers"]["api-deepseek-com"]["api_key"] == "sk-first"


def test_quick_add_no_url_raises():
    with pytest.raises(ValueError):
        mc.upsert_model({"id": "x/y", "model": "y"})


def test_explicit_provider_unchanged():
    mc.upsert_provider({"id": "known", "name": "Known", "base_url": "https://k.example/v1",
                        "api_key": "k1"})
    d = mc.upsert_model({"id": "known/m1", "provider": "known", "model": "m1"})
    assert len(d["providers"]) == 1
    m = next(x for x in d["models"] if x["id"] == "known/m1")
    assert m["provider"] == "known"


def test_adapter_for_quick_entry():
    from app.models.llm_registry import _adapter_for_entry
    providers = mc.upsert_model({
        "id": "api-x-com/m1",
        "base_url": "https://api.x.com/v1",
        "api_key": "kx",
        "model": "m1",
    })["providers"]
    entry = next(m for m in mc.load_models()["models"] if m["id"] == "api-x-com/m1")
    ad = _adapter_for_entry(entry, providers)
    assert ad.base_url == "https://api.x.com/v1"
    assert ad.api_key == "kx"
    assert ad.model == "m1"
