"""A2A 1.0 协议契约断言（零 HTTP / 零 LLM，快速验证硬切正确性）。

验证点：
- 服务端 dispatch：SendMessage / GetTask / CancelTask / SubscribeToTask 方法名；Part 用 {"text":..}（无 type/kind）
- 客户端发出：method=SendMessage、role=ROLE_USER、parts=[{"text":..}]、端点规整到根 /
- AgentCard：protocolVersion=1.0、url 指向 /、含 supportedInterfaces(jsonrpc)
- _resolve_target_url：各种输入规整到根 /

运行：python test_a2a_1_0.py
"""
from __future__ import annotations
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app import a2a_client as client
from app.a2a_server import dispatch, build_agent_card

results = []


def mark(name, ok, detail=""):
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


# ---------- 1. 服务端 dispatch：SendMessage ----------
try:
    resp = dispatch(
        "SendMessage",
        {"message": {"role": "ROLE_USER", "parts": [{"text": "hello"}]}},
        executor=lambda m: "echo:" + m,
        id_="1",
    )
    task = resp.get("result", {})
    art_text = task["artifacts"][0]["parts"][0]["text"]
    mark("dispatch SendMessage 返回 1.0 Part", art_text == "echo:hello", repr(art_text))
except Exception as e:
    mark("dispatch SendMessage 返回 1.0 Part", False, f"异常: {e}")

# ---------- 2. 服务端 dispatch：旧方法名必须拒（硬切） ----------
try:
    err = dispatch("message/send", {"message": {}}, executor=lambda m: "", id_="1")
    mark("硬切拒绝旧方法 message/send", "error" in err, str(err.get("error", {}).get("message")))
except Exception as e:
    mark("硬切拒绝旧方法 message/send", False, f"异常: {e}")

# ---------- 3. 服务端 dispatch：GetTask / CancelTask ----------
try:
    sent = dispatch(
        "SendMessage",
        {"message": {"role": "ROLE_USER", "parts": [{"text": "x"}]}},
        executor=lambda m: "done", id_="1",
    )
    tid = sent.get("result", {}).get("id")
    got = dispatch("GetTask", {"id": tid}, executor=lambda m: "", id_="1")
    cancelled = dispatch("CancelTask", {"id": tid}, executor=lambda m: "", id_="1")
    got_res = got.get("result", {})
    # GetTask 应成功返回 completed 任务
    got_ok = "error" not in got and got_res.get("status", {}).get("state") == "completed"
    # CancelTask 在终态任务上应返回 TASK_NOT_CANCELABLE(-32002)，而非 METHOD_NOT_FOUND(-32601)
    can_code = cancelled.get("error", {}).get("code")
    can_ok = can_code in (None, -32002)
    mark("GetTask/CancelTask 方法名可用",
         got_ok and can_ok,
         f"GetTask.state={got_res.get('status', {}).get('state')} CancelTask.code={can_code}")
except Exception as e:
    mark("GetTask/CancelTask 方法名可用", False, f"异常: {e}")

# ---------- 4. AgentCard 1.0 结构 ----------
try:
    card = build_agent_card(None, "http://h:1")
    ok_pv = card.get("protocolVersion") == "1.0.1" and card.get("supportedVersions") == ["1.0", "1.0.1"]
    ok_url = card.get("url") == "http://h:1/"
    si = card.get("supportedInterfaces") or []
    ok_si = bool(si) and si[0].get("url") == "http://h:1/" and si[0].get("transport") == "jsonrpc"
    mark("AgentCard 1.0 (protocolVersion/url/supportedInterfaces)",
         ok_pv and ok_url and ok_si,
         f"pv={card.get('protocolVersion')} url={card.get('url')} si={si}")
except Exception as e:
    mark("AgentCard 1.0 (protocolVersion/url/supportedInterfaces)", False, f"异常: {e}")

# ---------- 5. 客户端发出 wire format（monkeypatch HTTP） ----------
captured = {}


def _fake_post(url, method, params, *, timeout=180):
    captured["url"] = url
    captured["method"] = method
    captured["params"] = params
    return {"jsonrpc": "2.0", "id": "1",
            "result": {"status": {"state": "completed"}, "artifacts": [{"parts": [{"text": "ok"}]}]}}


client._post_jsonrpc = _fake_post
try:
    client.message_send("http://h:1/", "hi")
    ok_method = captured["method"] == "SendMessage"
    ok_role = captured["params"]["message"]["role"] == "ROLE_USER"
    ok_parts = captured["params"]["message"]["parts"] == [{"text": "hi"}]
    ok_url = captured["url"] == "http://h:1/"
    ok_mid = bool(captured["params"]["message"].get("messageId"))
    mark("客户端发出 SendMessage/ROLE_USER/{\"text\":..}/根路径",
         ok_method and ok_role and ok_parts and ok_url and ok_mid,
         f"method={captured.get('method')} role={captured['params']['message'].get('role')} url={captured.get('url')}")
except Exception as e:
    mark("客户端发出 SendMessage/ROLE_USER/{\"text\":..}/根路径", False, f"异常: {e}")

# ---------- 6. _resolve_target_url 规整到根 / ----------
try:
    cases = {
        "http://h:1/.well-known/agent-card.json": "http://h:1/",
        "http://h:1/a2a": "http://h:1/",
        "http://h:1/foo/": "http://h:1/foo/",
        "http://h:1": "http://h:1/",
    }
    ok_all = all(client._resolve_target_url(u) == exp for u, exp in cases.items())
    mark("_resolve_target_url 规整到根 /", ok_all, str({u: client._resolve_target_url(u) for u in cases}))
except Exception as e:
    mark("_resolve_target_url 规整到根 /", False, f"异常: {e}")

print("\n=== 汇总 ===")
passed = sum(1 for ok in results if ok)
print(f"{passed}/{len(results)} PASS")
sys.exit(0 if passed == len(results) else 1)
