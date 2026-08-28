"""体验副本就绪验证：端口/禁用清单/工具面检查。"""
import json
import time
import urllib.request

BASE = "http://127.0.0.1:8766"

def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))

# 等副本就绪
for _ in range(20):
    try:
        settings = get("/api/settings")
        break
    except Exception:
        time.sleep(2)
else:
    raise SystemExit("FAIL: 副本 8766 未就绪")

print("settings:", settings)

tools = get("/api/tools")["tools"]
names = [t["name"] for t in tools]
print("guest tools:", len(names))

danger = [n for n in ("power" + "shell", "code_exec", "delete_file", "db_execute",
                      "edit_file", "write_file", "image_gen", "parallel_delegate",
                      "a2a_delegate", "run_skill_script") if n in names]
print("危险工具残留:", danger or "无")
print("保留的关键体验工具:", [n for n in ("http_get", "tavily_search", "grep_code",
      "read_text_file", "read_file_lines", "remember", "recall") if n in names])
