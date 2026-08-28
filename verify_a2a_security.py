"""A2A 安全加固冒烟验证（不依赖真实 token）。
探：端点在线 / 无 token→401 / 错 token→401 / 卡片公开 / 目录本机。
"""
import json
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:{port}"

def req(method, url, body=None, token=None, as_json=True):
    data = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    r = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if as_json else raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, (json.loads(raw) if as_json else raw)
        except Exception:
            return e.code, raw
    except Exception as e:
        return "ERR", str(e)

SM = {"jsonrpc": "2.0", "id": "1", "method": "SendMessage",
      "params": {"message": {"role": "ROLE_USER", "parts": [{"text": "ping"}]}}}

results = []
for port in (8765, 8766):
    b = BASE.format(port=port)
    print(f"\n===== 实例 :{port} =====")
    # 1) 卡片公开
    st, card = req("GET", f"{b}/.well-known/agent-card.json")
    pv = card.get("protocolVersion") if isinstance(card, dict) else None
    print(f"[1] .well-known -> {st}  protocolVersion={pv}")
    results.append(("card_public", port, st == 200 and pv == "1.0"))

    # 2) 无 token SendMessage -> 401
    st, _ = req("POST", f"{b}/", body=SM)
    print(f"[2] POST / 无token -> {st} (期望 401)")
    results.append(("no_token_401", port, st == 401))

    # 3) 错 token -> 401
    st, _ = req("POST", f"{b}/", body=SM, token="wrong-token-xyz")
    print(f"[3] POST / 错token -> {st} (期望 401)")
    results.append(("wrong_token_401", port, st == 401))

    # 4) 目录本机
    st, _ = req("GET", f"{b}/api/a2a")
    print(f"[4] GET /api/a2a (本机) -> {st} (期望 200)")
    results.append(("dir_local", port, st == 200))

print("\n===== 汇总 =====")
allok = True
for name, port, ok in results:
    print(f"  [{'PASS' if ok else 'FAIL'}] {name} :{port}")
    allok = allok and ok
print("全部通过" if allok else "存在失败项")
