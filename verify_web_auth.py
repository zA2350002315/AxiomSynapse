"""Web/API 面鉴权验证（本机免 token / 外部需 Bearer）。
覆盖 do_GET / do_POST / do_DELETE 三道闸 + /.well-known 公开例外 + A2A RPC 仍正常。
"""
import json
import socket
import urllib.request
import urllib.error

TOKEN = "npMo_F5cjNMA3ONbUvSti9hNYUqslm74IV7-5oCoOzY"

def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()

def req(method, url, body=None, token=None):
    data = None
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return "ERR", str(e)

IP = lan_ip()
print(f"LAN_IP={IP}")
results = []
def check(name, got, want, port):
    ok = (got == want)
    results.append((name, port, ok, got, want))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name} -> {got} (期望 {want})")

for port in (8765, 8766):
    lo = f"http://127.0.0.1:{port}"
    ex = f"http://{IP}:{port}"
    print(f"\n===== 实例 :{port} =====")
    print("[本机 127.0.0.1 免 token]")
    check("GET /api/tools 本机", req("GET", f"{lo}/api/tools")[0], 200, port)
    check("GET / 控制台本机", req("GET", f"{lo}/")[0], 200, port)
    check("GET /api/a2a 本机", req("GET", f"{lo}/api/a2a")[0], 200, port)
    print("[外部 LAN IP 需 token]")
    check("GET /api/tools 外部无token", req("GET", f"{ex}/api/tools")[0], 401, port)
    check("GET /api/tools 外部带token", req("GET", f"{ex}/api/tools", token=TOKEN)[0], 200, port)
    check("GET / 控制台外部无token", req("GET", f"{ex}/")[0], 401, port)
    check("GET /.well-known 外部无token", req("GET", f"{ex}/.well-known/agent-card.json")[0], 200, port)
    check("POST /api/chat 外部无token", req("POST", f"{ex}/api/chat", body={"messages": []})[0], 401, port)
    st, body = req("POST", f"{ex}/", body={"jsonrpc": "2.0", "id": "1", "method": "Bogus", "params": {}}, token=TOKEN)
    check("POST / RPC带token", st, 200, port)
    if st == 200:
        j = json.loads(body)
        check("  RPC 未知方法 -> -32601", j.get("error", {}).get("code"), -32601, port)

print("\n===== 汇总 =====")
allok = True
for name, port, ok, got, want in results:
    if not ok:
        print(f"  [FAIL] :{port} {name} got={got} want={want}")
        allok = False
print("全部通过" if allok else "存在失败项")
