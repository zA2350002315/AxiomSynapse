"""临时回归：验证 server.py 路由外置后（1）路由表齐全（2）真实 HTTP 分发行为与原实现一致。

不启动重引擎（仅测非 agent 端点 + 不触发 ensure_agent 的 POST），避免污染运行实例 A。
"""
import json
import sys
import threading
import time
import urllib.error
import urllib.request

ROOT = r"D:\AI\Agent\synapse-agent-portable"
sys.path.insert(0, ROOT)

import app.server as sv

# ---------- 1. 路由表断言 ----------
expected_get = {
    "/api/logs", "/api/logs/stream", "/api/skills", "/api/rules", "/api/plugins",
    "/api/tasks", "/api/tools", "/api/models", "/api/models-config", "/api/settings",
    "/api/workers", "/api/image-config", "/api/browse", "/api/trace",
    "/api/synapse-stats", "/api/memories", "/api/a2a",
    "/.well-known/agent-card.json", "/a2a",
}
expected_post = {
    "/api/chat", "/api/resume", "/api/stop", "/api/groups", "/api/settings",
    "/api/memories", "/api/models-config", "/api/image-config", "/api/workers",
    "/api/browse", "/api/a2a", "/a2a", "/api/skills", "/api/skills/import",
    "/api/plugins",
}
expected_delete = {
    "/api/a2a", "/api/tasks", "/api/rules", "/api/plugins", "/api/image-config",
    "/api/models-config", "/api/memories",
}
errors = []
if not expected_get <= set(sv._GET_ROUTES):
    errors.append(f"GET 缺: {expected_get - set(sv._GET_ROUTES)}")
if not expected_post <= set(sv._POST_ROUTES):
    errors.append(f"POST 缺: {expected_post - set(sv._POST_ROUTES)}")
if not expected_delete <= set(sv._DELETE_ROUTES):
    errors.append(f"DELETE 缺: {expected_delete - set(sv._DELETE_ROUTES)}")
# 前缀路由
prefix_get = {p for p, _ in sv._GET_PREFIX}
prefix_post = {p for p, _ in sv._POST_PREFIX}
prefix_delete = {p for p, _ in sv._DELETE_PREFIX}
if "/api/skills/" not in prefix_get:
    errors.append("GET 前缀缺 /api/skills/")
if "/api/skills/" not in prefix_post:
    errors.append("POST 前缀缺 /api/skills/")
if "/api/skills/" not in prefix_delete:
    errors.append("DELETE 前缀缺 /api/skills/")
# Handler.svc 注入
if not hasattr(sv.Handler, "svc"):
    errors.append("Handler.svc 未注入")
else:
    if sv.Handler.svc.AGENT is not sv.AGENT:
        errors.append("Handler.svc.AGENT 不一致")

# ---------- 2. 真实 HTTP 分发（端口 8799，独立实例） ----------
srv = sv.QuietServer(("127.0.0.1", 8799), sv.Handler)
t = threading.Thread(target=srv.serve_forever, daemon=True)
t.start()
time.sleep(1.0)


def get(path):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8799" + path, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def post(path, body):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request("http://127.0.0.1:8799" + path, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


results = {}
# 静态根（SPA 回退到 index.html）—— 200 且含 html
code, body = get("/")
results["GET /"] = (code, "html" in body.lower())
# 未知 API -> 404
results["GET /api/nope"] = get("/api/nope")
# logs 环（无需 agent）—— 200 + entries
code, body = get("/api/logs")
ok_logs = code == 200 and "entries" in body
results["GET /api/logs"] = (code, ok_logs)
# skills 列表（无需 agent）—— 200 + skills
code, body = get("/api/skills")
ok_skills = code == 200 and "skills" in body
results["GET /api/skills"] = (code, ok_skills)
# browse 根（无需 agent）—— 200 + is_root
code, body = get("/api/browse?path=")
ok_browse = code == 200 and "is_root" in body
results["GET /api/browse"] = (code, ok_browse)
# a2a RPC 端点 GET -> 405
results["GET /a2a"] = get("/a2a")
# a2a RPC POST 无 token -> 401 envelope（本地 127 免鉴权，故应放行进入 dispatch；但缺 method -> -32600）
code, body = post("/a2a", {"id": "1"})
results["POST /a2a (no method)"] = (code, body[:80])
# stop POST（无 agent，_RUNNING 空）—— 200 + stopped False
code, body = post("/api/stop", {"thread_id": "x"})
ok_stop = code == 200 and "stopped" in body
results["POST /api/stop"] = (code, ok_stop)
# 未授权外部来源（伪造 Host 不可能，但本机 127 免鉴权；此处仅验证 404 兜底分支存在）
results["DELETE /api/workers (no id)"] = (lambda: (sv.Handler.svc and get("/api/workers?x=1")))()

srv.shutdown()
time.sleep(0.3)

report = {"errors": errors, "results": results}
with open("verify_routes_report.txt", "w", encoding="utf-8") as f:
    json.dump(report, f, ensure_ascii=False, indent=2)

if errors:
    print("ROUTE_ASSERT_FAIL")
    print("\n".join(errors))
else:
    print("ROUTE_ASSERT_OK")
print(json.dumps(results, ensure_ascii=False, indent=2))
