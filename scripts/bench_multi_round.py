"""多轮 A/B 基准：默认 loop vs 程序路由（程序物化）。

前置：后端已启动（默认 127.0.0.1:8765），且配置好云端模型（如 ARK_API_KEY）。
运行：python scripts/bench_multi_round.py
产物：build/bench_multi.json（供 scripts/plot_bench.py 绘图）
"""
import json, os, time, urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "http://127.0.0.1:8765"
LOG = os.path.join(REPO, "data", "logs", "backend.out")
OUT_DIR = os.path.join(REPO, "build")
N_ROUNDS = 5

TASK = ("请帮我统计 workspace\\prog_fixt 目录下一共有多少个 txt 文件，"
        "读取并汇总每个文件名，然后生成一份 report_program_route.txt "
        "放到 workspace 目录，里面列出文件总数和全部文件名。")


def post(path, payload):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=900) as r:
        return json.loads(r.read().decode())


def llm_lines():
    try:
        return open(LOG, encoding="utf-8", errors="ignore").read().count("[llm:")
    except OSError:
        return 0


def one(thread):
    n0 = llm_lines()
    t0 = time.monotonic()
    res = post("/api/chat", {"thread_id": thread, "mode": "code",
                             "messages": [{"role": "user", "content": TASK}]})
    dt = time.monotonic() - t0
    d = res.get("data") or {}
    return {
        "elapsed_s": round(dt, 2),
        "llm_calls": llm_lines() - n0,
        "steps": d.get("step_count"),
        "total_tokens": d.get("total_tokens"),
        "input_tokens": d.get("input_tokens"),
        "output_tokens": (d.get("total_tokens", 0) or 0) - (d.get("input_tokens", 0) or 0),
        "cache_hit_rate": d.get("cache_hit_rate"),
    }


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    d = os.path.join(REPO, "workspace", "prog_fixt")
    os.makedirs(d, exist_ok=True)
    for nm, c in (("a.txt", "alpha"), ("b.txt", "beta!"), ("c.txt", "gamma-7")):
        with open(os.path.join(d, nm), "w") as f:
            f.write(c)
    for pid in ("count-txt-report", "count-txt-and-report"):
        try:
            post("/api/program", {"action": "delete", "program_id": pid})
        except Exception:
            pass

    rows = []
    for r in range(N_ROUNDS):
        post("/api/program", {"action": "set_routing", "enabled": False})
        loop = one(f"mloop-{r}")
        post("/api/program", {"action": "set_routing", "enabled": True})
        prog = one(f"mprog-{r}")
        kind = "首次(含编译)" if r == 0 else "复用"
        rows.append({"round": r + 1, "program_kind": kind,
                     "loop": loop, "program": prog})
        print(f"round {r+1}: loop {loop['elapsed_s']}s/{loop['total_tokens']}tok | "
              f"prog({kind}) {prog['elapsed_s']}s/{prog['total_tokens']}tok", flush=True)

    post("/api/program", {"action": "set_routing", "enabled": False})
    out = os.path.join(OUT_DIR, "bench_multi.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    print("SAVED", out)


if __name__ == "__main__":
    main()
