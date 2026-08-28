"""隔离验证：工具 TTL 缓存语义（TTL 内命中 / 过期失效 / 排除名单）。"""
import sys
import time

sys.path.insert(0, r"D:\Agent\synapse-agent")
from app.graph_runtime import _TOOL_CACHE_NO  # noqa: E402
from app.write_ops import is_write_action  # noqa: E402

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        fails.append(name)


cache = {}
ttl = 30.0
calls = {"n": 0}


def fake_call(name, args, ok=True):
    """模拟 tool_node 的缓存分支（与 graph_runtime 实现同逻辑）。"""
    cacheable = (ttl > 0 and name not in _TOOL_CACHE_NO
                 and "image" not in name.lower()
                 and not is_write_action(name, set()))
    ck = f"{name}|{args}"
    hit = None
    if cacheable:
        h = cache.get(ck)
        if h is not None and h[0] <= time.time():
            cache.pop(ck, None)
            h = None
        if h is not None:
            return ("HIT", h[1]), cacheable
    calls["n"] += 1
    result = f"result-of-{name}-{calls['n']}" if ok else None
    if cacheable and ok:
        cache[ck] = (time.time() + ttl, result)
    return (result, cacheable)


def is_hit(r):
    return isinstance(r[0], tuple) and r[0][0] == "HIT"


# 1. 只读工具：TTL 内同参数第二次命中缓存
r1 = fake_call("grep_code", {"pattern": "abc"})
r2 = fake_call("grep_code", {"pattern": "abc"})
check("read tool: first real call", r1[0] == "result-of-grep_code-1" and r1[1] is True)
check("read tool: second is HIT with same value", is_hit(r2) and r2[0][1] == r1[0])
check("read tool: real call count == 1", calls["n"] == 1)

# 2. TTL 过期后重新执行
for k in list(cache):
    cache[k] = (time.time() - 1, cache[k][1])
r3 = fake_call("grep_code", {"pattern": "abc"})
check("expired: re-executes", r3[0] == "result-of-grep_code-2" and calls["n"] == 2)

# 3. 排除名单：执行/委派/写记忆类每次都真执行（各调两次，真实执行数应各 +2）
n0 = calls["n"]
for t in ("code_exec", "remember", "parallel_delegate", "powershell"):
    fake_call(t, {"x": 1})
    fake_call(t, {"x": 1})
check("no-cache for exec/remember/delegate set", calls["n"] == n0 + 8)

# 4. 写类工具（is_write_action 动态判定）永不缓存
n0 = calls["n"]
for t in ("write_file", "edit_file", "delete_file"):
    fake_call(t, {"p": 1})
    fake_call(t, {"p": 1})
check("no-cache for write tools", calls["n"] == n0 + 6)

# 5. 生图类按名排除
fake_call("image_gen", {"p": 1})
fake_call("image_gen", {"p": 1})
check("no-cache for image_gen", calls["n"] == n0 + 6 + 2)

# 6. 不同参数不同 key
a1 = fake_call("grep_code", {"pattern": "xyz"})
a2 = fake_call("grep_code", {"pattern": "xyz"})
check("same args hit again", is_hit(a2) and a2[0][1] == a1[0])
a3 = fake_call("grep_code", {"pattern": "zzz"})
check("diff args re-executes", not is_hit(a3))

print("\n" + ("ALL PASS" if not fails else f"FAILED: {fails}"))
sys.exit(1 if fails else 0)
