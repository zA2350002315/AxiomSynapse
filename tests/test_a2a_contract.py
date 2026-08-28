"""A2A 双向契约断言（零 HTTP / 零 LLM）—— 对应《A2A-互联指南》「双向契约」段。

覆盖：JSON-RPC envelope 错误 / message 字段约束 / 仅 text part / contextId 幂等 /
SubscribeToTask 同步快照 / 卡片 capabilities 如实。
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import a2a_server as srv  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_tasks(tmp_path, monkeypatch):
    # 隔离持久化文件：任务表走临时文件，不污染项目根 a2a_tasks.json
    monkeypatch.setattr(srv, "TASKS_FILE", tmp_path / "a2a_tasks.json")
    with srv._LOCK:
        srv._TASKS.clear()
        srv._CTX_INDEX.clear()
        srv._LOADED = False
    yield
    with srv._LOCK:
        srv._TASKS.clear()
        srv._CTX_INDEX.clear()
        srv._LOADED = False


def _send(params, *, exec_calls=None, id_="1"):
    def _exec(m):
        if exec_calls is not None:
            exec_calls.append(m)
        return "ok:" + m

    return srv.dispatch("SendMessage", params, executor=_exec, id_=id_)


# ---------- 契约①：JSON-RPC envelope 错误 ----------
class TestEnvelope:
    def test_error_has_envelope_shape(self):
        err = srv._rpc_error("9", -32602, "测试错误")
        assert err["jsonrpc"] == "2.0"
        assert err["id"] == "9"
        assert err["error"]["code"] == -32602
        assert err["error"]["message"] == "测试错误"
        assert "result" not in err

    def test_unknown_method_code(self):
        err = srv.dispatch("Bogus", {}, executor=lambda m: "", id_="1")
        assert err["error"]["code"] == -32601

    def test_legacy_method_rejected(self):
        err = srv.dispatch("message/send", {}, executor=lambda m: "", id_="1")
        assert err["error"]["code"] == -32601

    def test_task_not_found(self):
        err = srv.dispatch("GetTask", {"id": "task-nope"}, executor=lambda m: "", id_="1")
        assert err["error"]["code"] == -32001

    def test_cancel_terminal_task(self):
        resp = _send({"message": {"role": "ROLE_USER", "parts": [{"text": "x"}]}})
        tid = resp["result"]["id"]
        err = srv.dispatch("CancelTask", {"id": tid}, executor=lambda m: "", id_="1")
        assert err["error"]["code"] == -32002  # 已完成任务不可取消


# ---------- 契约②：message 字段约束 ----------
class TestMessageConstraints:
    def test_message_must_be_object(self):
        err = _send({"message": "not-a-dict"})
        assert err["error"]["code"] == -32602
        assert "message" in err["error"]["message"]

    def test_parts_must_be_nonempty(self):
        for bad in ({"message": {"role": "ROLE_USER", "parts": []}},
                    {"message": {"role": "ROLE_USER"}},
                    {}):
            err = _send(bad)
            assert err["error"]["code"] == -32602, bad

    def test_non_text_part_rejected(self):
        # file part 必须明确拒绝（不静默丢弃）
        err = _send({"message": {"role": "ROLE_USER",
                                 "parts": [{"file": {"bytes": "AA==", "mediaType": "text/plain", "name": "a.txt"}}]}})
        assert err["error"]["code"] == -32602
        assert "text" in err["error"]["message"]

    def test_mixed_parts_rejected(self):
        err = _send({"message": {"role": "ROLE_USER",
                                 "parts": [{"text": "hi"}, {"url": "http://x/", "mediaType": "text/plain"}]}})
        assert err["error"]["code"] == -32602

    def test_empty_text_rejected(self):
        err = _send({"message": {"role": "ROLE_USER", "parts": [{"text": ""}]}})
        assert err["error"]["code"] == -32602

    def test_multiple_text_parts_concatenated(self):
        calls = []
        resp = _send({"message": {"role": "ROLE_USER",
                                  "parts": [{"text": "a"}, {"text": "b"}]}}, exec_calls=calls)
        assert calls == ["a\nb"]  # 多 text part 以换行拼接为任务文本
        assert resp["result"]["status"]["state"] == "completed"


# ---------- 契约⑤：contextId 幂等（防重试重复执行） ----------
class TestIdempotency:
    def test_same_context_reuses_task(self):
        calls = []
        p = {"contextId": "ctx-1", "message": {"role": "ROLE_USER", "parts": [{"text": "go"}]}}
        r1 = _send(p, exec_calls=calls)
        r2 = _send(p, exec_calls=calls)
        assert r1["result"]["id"] == r2["result"]["id"]  # 同一 task
        assert len(calls) == 1  # executor 只跑一次（不重复执行）

    def test_different_contexts_independent(self):
        calls = []
        _send({"contextId": "ctx-a", "message": {"role": "ROLE_USER", "parts": [{"text": "1"}]}}, exec_calls=calls)
        _send({"contextId": "ctx-b", "message": {"role": "ROLE_USER", "parts": [{"text": "2"}]}}, exec_calls=calls)
        assert len(calls) == 2

    def test_no_context_id_always_new_task(self):
        calls = []
        r1 = _send({"message": {"role": "ROLE_USER", "parts": [{"text": "x"}]}}, exec_calls=calls)
        r2 = _send({"message": {"role": "ROLE_USER", "parts": [{"text": "x"}]}}, exec_calls=calls)
        assert r1["result"]["id"] != r2["result"]["id"]
        assert len(calls) == 2

    def test_idempotent_task_carries_completed_state(self):
        calls = []
        p = {"contextId": "ctx-z", "message": {"role": "ROLE_USER", "parts": [{"text": "hi"}]}}
        r1 = _send(p, exec_calls=calls)
        r2 = _send(p, exec_calls=calls)
        assert r2["result"]["status"]["state"] == "completed"
        assert r2["result"]["artifacts"][0]["parts"][0]["text"] == "ok:hi"


# ---------- 契约③：方法支持矩阵 / SubscribeToTask 同步快照 ----------
class TestMethodMatrix:
    def test_subscribe_returns_snapshot(self):
        resp = _send({"message": {"role": "ROLE_USER", "parts": [{"text": "x"}]}})
        tid = resp["result"]["id"]
        sub = srv.dispatch("SubscribeToTask", {"id": tid}, executor=lambda m: "", id_="1")
        assert "error" not in sub
        assert sub["result"]["status"]["state"] == "completed"  # 非 SSE 时返回同步快照

    def test_task_id_unique(self):
        ids = {_send({"message": {"role": "ROLE_USER", "parts": [{"text": "x"}]}})["result"]["id"]
               for _ in range(5)}
        assert len(ids) == 5


# ---------- 契约⑤b：任务持久化（重启不丢） ----------
class TestPersistence:
    def test_task_persisted_to_disk(self):
        resp = _send({"contextId": "ctx-p1", "message": {"role": "ROLE_USER", "parts": [{"text": "hi"}]}})
        tid = resp["result"]["id"]
        assert srv.TASKS_FILE.exists()
        data = json.loads(srv.TASKS_FILE.read_text(encoding="utf-8"))
        assert tid in data["tasks"]
        assert data["context_index"]["ctx-p1"] == tid

    def test_reload_recovers_tasks(self, tmp_path):
        resp = _send({"contextId": "ctx-p2", "message": {"role": "ROLE_USER", "parts": [{"text": "x"}]}})
        tid = resp["result"]["id"]
        # 模拟重启：清空内存 + 重置加载标记 → 重新从磁盘恢复
        with srv._LOCK:
            srv._TASKS.clear()
            srv._CTX_INDEX.clear()
            srv._LOADED = False
        got = srv.dispatch("GetTask", {"id": tid}, executor=lambda m: "", id_="1")
        assert "error" not in got
        assert got["result"]["id"] == tid
        assert got["result"]["status"]["state"] == "completed"  # 终态也恢复
        # contextId 幂等索引也恢复
        again = _send({"contextId": "ctx-p2", "message": {"role": "ROLE_USER", "parts": [{"text": "x"}]}})
        assert again["result"]["id"] == tid

    def test_corrupt_file_tolerated(self, tmp_path):
        (tmp_path / "a2a_tasks.json").write_text("{broken", encoding="utf-8")
        with srv._LOCK:
            srv._TASKS.clear()
            srv._CTX_INDEX.clear()
            srv._LOADED = False
        # 损坏文件不炸：从空任务表开始
        err = srv.dispatch("GetTask", {"id": "task-any"}, executor=lambda m: "", id_="1")
        assert err["error"]["code"] == -32001

    def test_read_task_snapshot(self):
        resp = _send({"message": {"role": "ROLE_USER", "parts": [{"text": "z"}]}})
        tid = resp["result"]["id"]
        snap = srv.read_task(tid)
        assert snap is not None and snap["id"] == tid
        assert srv.read_task("task-none") is None


# ---------- 契约④：卡片 capabilities 如实 ----------
class TestCardCapabilities:
    def test_capabilities_declared(self):
        card = srv.build_agent_card(None, "http://h:1")
        caps = card.get("capabilities", {})
        # streaming 有真实 SSE 实现（_sse_a2a），可声明 true；push 未实现须 false
        assert caps.get("streaming") is True
        assert caps.get("pushNotifications") is False

    def test_card_supports_rpc(self):
        card = srv.build_agent_card(None, "http://h:1")
        si = card["supportedInterfaces"][0]
        assert si["transport"] == "jsonrpc" and si["protocolVersion"] == "1.0.1"
        # v1.0.1 扩展：声明可互通的协议版本集（向后兼容 1.0）
        assert card["protocolVersion"] == "1.0.1"
        assert card["supportedVersions"] == ["1.0", "1.0.1"]


# ---------- 契约⑦：对端实现差异兼容（Hermes 风格 result.task 包裹） ----------
class TestPeerCompat:
    def test_normalize_task_wrapped_result(self):
        from app.a2a_client import _normalize_result
        # Hermes 风格：result.task.{status,artifacts,...} 多包一层
        hermes = {
            "task": {
                "id": "task-x", "contextId": "ctx-y",
                "status": {"state": "TASK_STATE_COMPLETED", "message": {"parts": [{"text": "PONG"}]}},
                "artifacts": [{"parts": [{"text": "PONG"}]}],
            }
        }
        out = _normalize_result(hermes)
        assert out["id"] == "task-x"
        assert out["artifacts"][0]["parts"][0]["text"] == "PONG"

    def test_normalize_standard_result_unchanged(self):
        from app.a2a_client import _normalize_result
        std = {"id": "task-s", "status": {"state": "completed"}, "artifacts": []}
        assert _normalize_result(std) == std

    def test_delegate_hermes_style_returns_text(self, monkeypatch):
        from app import a2a_client
        # mock 网络层（_post_jsonrpc）返回 Hermes 风格包裹；message_send 的真实 normalize 应生效
        captured = {}

        def fake_post(url, method, params, **kw):
            captured["url"] = url
            assert method == "SendMessage"
            return {"jsonrpc": "2.0", "id": "1", "result": {
                "task": {"id": "t", "status": {"state": "TASK_STATE_COMPLETED"},
                         "artifacts": [{"parts": [{"text": "HERMES-OK"}]}]}}}

        monkeypatch.setattr(a2a_client, "_post_jsonrpc", fake_post)
        monkeypatch.setattr(a2a_client, "_resolve_target_url", lambda ref: "http://h:1/")
        r = a2a_client.delegate_to_agent("hermes", "hi")
        assert r == "HERMES-OK"
        assert captured["url"] == "http://h:1/"
