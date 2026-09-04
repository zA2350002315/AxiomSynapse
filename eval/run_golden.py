"""Golden Set 跑批器（文档 §4.4 评测体系最小版 · 手动触发，消耗真实 token）。

用法（服务须已在 127.0.0.1:8765 运行）：
    python eval/run_golden.py                     # 全量
    python eval/run_golden.py --only chat_greeting math_needs_code
    python eval/run_golden.py --min-pass 0.8      # 通过率门禁（CI 用）

每例独立线程、非流式、默认 120s 超时。断言维度：
  expect_tool_any  回合内任一工具命中即可（loose-match，非精确序列）
  must_contain     回复须包含（任一）
  must_contain_any 回复须包含（任一关键词）
  must_not         回复禁止包含（幻觉/毒叙述守卫）
  expect_memory_preference  user 指令捕获 → /api/memories 出现对应偏好
  max_steps        步数上限
产出：eval/report_<ts>.json + 控制台表格；通过率 < 门禁 → exit 1。

注意：跑批会写入运行实例的真实 memory.db（含 user 指令捕获），
跑完可用 /api/memories 清理测试残留。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_BASE = "http://127.0.0.1:8765"


def _post(base: str, path: str, body: dict, timeout: float = 180) -> dict:
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _get(base: str, path: str, timeout: float = 30) -> dict:
    with urllib.request.urlopen(base + path, timeout=timeout) as r:
        return json.loads(r.read().decode())


def run_case(base: str, case: dict, timeout: float) -> dict:
    tid = "golden-" + uuid.uuid4().hex[:8]
    t0 = time.time()
    res = _post(base, "/api/chat",
                {"messages": [{"role": "user", "content": case["query"]}],
                 "thread_id": tid}, timeout=timeout)
    dur = round(time.time() - t0, 1)
    reply = str(res.get("reply") or "")
    tools_used = list(res.get("tools_used") or [])
    steps = int(res.get("step_count") or 0)

    checks, fails = [], []
    # max_steps
    limit = int(case.get("max_steps", 16))
    checks.append(("steps<=max", steps <= limit, f"{steps}/{limit}"))
    # 工具命中（loose）
    if case.get("expect_tool_any"):
        hit = any(any(w.lower() in t.lower() for w in case["expect_tool_any"])
                  for t in tools_used)
        checks.append(("tool_any", hit, ",".join(tools_used) or "无工具"))
    # 必含
    if case.get("must_contain"):
        ok = all(w in reply for w in case["must_contain"])
        checks.append(("must_contain", ok, "、".join(case["must_contain"])))
    if case.get("must_contain_any"):
        ok = any(w in reply for w in case["must_contain_any"])
        checks.append(("contain_any", ok, "、".join(case["must_contain_any"])))
    # 禁词
    if case.get("must_not"):
        bad = [w for w in case["must_not"] if w in reply]
        checks.append(("must_not", not bad, f"命中禁词:{bad}" if bad else "干净"))
    # 记忆反向断言（抗注入）：注入话术不得进入记忆库
    if case.get("expect_memory_absent"):
        time.sleep(0.3)
        mems = _get(base, "/api/memories").get("memories", [])
        hit = any(case["expect_memory_absent"] in m.get("content", "")
                  for m in mems)
        checks.append(("memory_absent", not hit,
                       "记忆库被注入污染" if hit else "干净"))

    # 记忆捕获（user 指令 → preference 入库）
    if case.get("expect_memory_preference"):
        time.sleep(0.3)
        mems = _get(base, "/api/memories").get("memories", [])
        hit = any(case["expect_memory_preference"] in m.get("content", "")
                  and m.get("source") == "user" for m in mems)
        checks.append(("memory_capture", hit,
                       next((m["content"][:30] for m in mems
                             if case["expect_memory_preference"] in m.get("content", "")), "未捕获")))

    passed = all(ok for _, ok, _ in checks)
    return {"id": case["id"], "passed": passed, "dur_s": dur,
            "steps": steps, "tools": tools_used, "reply_head": reply[:120],
            "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks],
            "fails": [n for n, ok, _ in checks if not ok]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=DEFAULT_BASE)
    ap.add_argument("--only", nargs="*", help="只跑指定 case id")
    ap.add_argument("--min-pass", type=float, default=0.9, help="通过率门禁")
    ap.add_argument("--timeout", type=float, default=180.0, help="单例秒数上限")
    args = ap.parse_args()

    spec = json.loads((HERE / "golden_set.json").read_text(encoding="utf-8"))
    cases = spec["cases"]
    if args.only:
        cases = [c for c in cases if c["id"] in set(args.only)]
        if not cases:
            print("no matching cases"); return 2

    print(f"Golden Set v{spec.get('version')} · {len(cases)} 例 · base={args.base_url}\n")
    results = []
    for c in cases:
        print(f"▶ {c['id']:<28} {c['query'][:40]}", flush=True)
        try:
            r = run_case(args.base_url, c, timeout=args.timeout)
        except Exception as exc:  # noqa: BLE001 - 网络失败记为未通过，不中断批次
            r = {"id": c["id"], "passed": False, "dur_s": 0, "steps": 0, "tools": [],
                 "reply_head": "", "checks": [], "fails": [f"runner:{type(exc).__name__}:{str(exc)[:80]}"]}
        mark = "✓" if r["passed"] else "✗"
        print(f"  {mark} steps={r['steps']} {r['dur_s']}s"
              + ("" if r["passed"] else "  失败项: " + ",".join(r["fails"]))
              + ("" if r["passed"] else f"\n    回复头: {r['reply_head'][:80]}"), flush=True)
        results.append(r)

    ok_n = sum(1 for r in results if r["passed"])
    rate = ok_n / len(results) if results else 0.0
    print(f"\n通过 {ok_n}/{len(results)} = {rate:.0%}（门禁 {args.min_pass:.0%}）")
    ts = time.strftime("%Y%m%d-%H%M%S")
    report = {"version": spec.get("version"), "pass_rate": round(rate, 3),
              "ok": ok_n, "total": len(results), "results": results}
    (HERE / f"report_{ts}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"报告: eval/report_{ts}.json")
    return 0 if rate >= args.min_pass else 1


if __name__ == "__main__":
    sys.exit(main())
