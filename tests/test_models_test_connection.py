"""test_models_test_connection.py — test_connection（保存连接/模型前最小 chat 实测）验证。

fail-closed 语义：任何失败返回 {ok: False, error}，不抛错；只有真实 2xx 才算可用。
网络全部 mock，不发真实请求。
"""
import json
from io import BytesIO
from unittest.mock import patch

import pytest

from app import models_config as mc


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "MODELS_FILE", tmp_path / "models.json")
    yield


def _http_error(code: int, body: dict):
    import urllib.error as err
    return err.HTTPError("http://x", code, "err", {},
                         BytesIO(json.dumps(body).encode("utf-8")))


class _FakeResp:
    def __init__(self, payload: bytes = b"{}"):
        self._p = payload

    def read(self):
        return self._p

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_chat_2xx_ok():
    with patch("urllib.request.urlopen", return_value=_FakeResp()) as m:
        r = mc.test_connection("https://api.x.com/v1", api_key="sk-1",
                               model="m1", wire_api="chat")
    assert r["ok"] is True
    assert r["model"] == "m1"
    assert "latency_ms" in r
    # 请求打到 /chat/completions，body 是最小 ping
    req = m.call_args[0][0]
    assert req.full_url == "https://api.x.com/v1/chat/completions"
    payload = json.loads(req.data.decode("utf-8"))
    assert payload["max_tokens"] == 1
    assert payload["messages"][0]["content"] == "ping"


def test_http_401_extracts_error_message():
    with patch("urllib.request.urlopen",
               side_effect=_http_error(401, {"error": {"message": "Invalid API key"}})):
        r = mc.test_connection("https://api.x.com/v1", api_key="bad",
                               model="m1")
    assert r["ok"] is False
    assert "401" in r["error"]
    assert "Invalid API key" in r["error"]


def test_http_403_anthropic_endpoint():
    with patch("urllib.request.urlopen",
               side_effect=_http_error(403, {"error": {"message": "forbidden"}})):
        r = mc.test_connection("https://api.anthropic.com/v1", api_key="k",
                               model="claude-x", wire_api="anthropic")
    assert r["ok"] is False
    assert "403" in r["error"]


def test_network_error_fail_closed():
    with patch("urllib.request.urlopen", side_effect=OSError("conn refused")):
        r = mc.test_connection("http://127.0.0.1:9/v1", api_key="k", model="m")
    assert r["ok"] is False
    assert "conn refused" in r["error"]


def test_empty_base_url():
    r = mc.test_connection("", api_key="k", model="m")
    assert r["ok"] is False
    assert "base_url" in r["error"]


def test_empty_model_falls_back_to_discover():
    with patch.object(mc, "discover_models", return_value=["a", "b"]) as dm:
        r = mc.test_connection("https://api.x.com/v1", api_key="k")
    assert r["ok"] is True
    dm.assert_called_once()
    with patch.object(mc, "discover_models", return_value=[]):
        r2 = mc.test_connection("https://api.x.com/v1", api_key="k")
    assert r2["ok"] is False


def test_empty_key_reuses_stored_provider_key():
    # 预置 provider：key 留空时按 base_url 补 key
    mc.upsert_provider({"id": "x", "name": "X", "base_url": "https://api.x.com/v1",
                        "api_key": "sk-stored"})
    seen = {}

    def _fake_urlopen(req, timeout=None, **kw):
        seen["auth"] = req.headers.get("Authorization")
        return _FakeResp()

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        r = mc.test_connection("https://api.x.com/v1", model="m1")
    assert r["ok"] is True
    assert seen["auth"] == "Bearer sk-stored"


def test_wire_responses_payload():
    def _fake(req, timeout=None, **kw):
        seen["url"] = req.full_url
        seen["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp()

    seen = {}
    with patch("urllib.request.urlopen", side_effect=_fake):
        mc.test_connection("https://api.x.com/v1", api_key="k", model="m",
                           wire_api="responses")
    assert seen["url"].endswith("/responses")
    assert seen["body"]["input"] == "ping"


def test_discover_reuses_key_only_for_matching_saved_endpoint():
    mc.upsert_provider({"id": "x", "name": "X", "base_url": "https://api.x.com/v1", "api_key": "saved-key"})
    seen = []
    def fake(req, timeout=None):
        seen.append(req.headers.get("Authorization"))
        return _FakeResp(b'{"data":[{"id":"m1"}]}')
    with patch("urllib.request.urlopen", side_effect=fake):
        assert mc.discover_models("https://api.x.com/v1") == ["m1"]
        assert mc.discover_models("https://other.example/v1") == ["m1"]
    assert seen == ["Bearer saved-key", "Bearer "]
