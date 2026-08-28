"""eval 跑分器 —— 真实 LLM 基准：成功率 + 耗时 + token 成本，结果写 README 当卖点。

用法：
    python -m eval.run_eval                 # HTTP 模式：跑运行中的实例（默认 127.0.0.1:8765）
    python -m eval.run_eval --base http://127.0.0.1:8765 --repeat 2
    python -m eval.run_eval --offline       # 离线 mock：不调 LLM，只验证框架（测试用）

指标：
- 成功率（grader 自动判定）
- 平均耗时（wall time）
- token：从 GraphTracer run_end 事件取累计 usage（prompt/completion/cache hit）
- 成本估算：按 DeepSeek deepseek-chat 官方价（常量，可改）
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.tasks import EVAL_TASKS  # noqa: E402

# DeepSeek deepseek-chat 官方价（¥/百万 token，2026 常价，估算用；改这里即可）
PRICES = {
    "input": 2.0,          # 输入（含缓存未命中）
    "cache_hit": 0.5,      # 缓存命中输入（DeepSeek 上下文缓存）
    "output": 8.0,         # 输出
}
DEFAULT_MODEL = "deepseek-v4-flash"
BENCHMARK_FILE = ROOT / "eval" / "benchmark.md"
README_FILE = ROOT / "README.md"
# README 里由脚本维护的基准段（marker 之间自动刷新）
README_MARK = ("<!-- EVAL-START -->", "<!-- EVAL-END -->")


# ============================================================================
# 客户端：HTTP 模式（真实实例） / offline 模式（mock，测试用）
# ============================================================================
class HttpClient:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def _post(self, path: str, obj: Dict[str, Any], timeout: int = 180) -> Dict[str, Any]:
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(obj).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _get(self, path: str, timeout: int = 30) -> Dict[str, Any]:
        with urllib.request.urlopen(self.base + path, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def chat(self, thread_id: str, prompt: str, model: str, task_id: Optional[str] = None) -> Dict[str, Any]:
        """跑一轮任务；遇 HITL 挂起自动审批放行（eval 无人值守）。"""
        chat = self._post("/api/chat", {
            "messages": [{"role": "user", "content": prompt}],
            "thread_id": thread_id,
            "model": model,
        })
        if chat.get("pending") and chat.get("task") == "tool_approval":
            chat = self._post("/api/resume", {
                "thread_id": chat.get("thread_id"),
                "decision": "approve",
            })
        return chat

    def token_totals(self, thread_id: str) -> Dict[str, int]:
        """从 tracer 事件里汇总该 thread 的 run_end 累计 tokens。"""
        try:
            trace = self._get("/api/trace")
        except Exception:  # noqa: BLE001
            return {}
        total: Dict[str, int] = {}
        for ev in trace.get("events", []):
            if ev.get("thread_id") != thread_id or ev.get("event") != "run_end":
                continue
            for k, v in (ev.get("tokens") or {}).items():
                total[k] = total.get(k, 0) + int(v or 0)
        return total


class OfflineClient:
    """离线 mock：不调 LLM，验证 runner/报告框架（tests 用）。"""

    def __init__(self, fake_reply: str = "中国的首都是北京。", ok_ids: Optional[List[str]] = None):
        self.fake_reply = fake_reply
        self.ok_ids = set(ok_ids or [])

    def chat(self, thread_id: str, prompt: str, model: str, task_id: Optional[str] = None) -> Dict[str, Any]:
        if task_id in self.ok_ids:
            return {"reply": self.fake_reply, "tools_used": [], "step_count": 1, "tool_calls": []}
        return {"reply": "完全无关的回答", "tools_used": [], "step_count": 1, "tool_calls": []}

    def token_totals(self, thread_id: str) -> Dict[str, int]:
        return {"prompt_tokens": 500, "completion_tokens": 120, "total_tokens": 620}


# ============================================================================
# 跑分
# ============================================================================
def run_eval(client: Any, tasks: List[Dict[str, object]], repeat: int = 1,
             model: str = DEFAULT_MODEL) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for task in tasks:
        tid = task["id"]
        for r in range(1, repeat + 1):
            thread = f"eval-{tid}-{r}-{uuid.uuid4().hex[:6]}"
            t0 = time.monotonic()
            try:
                chat = client.chat(thread, str(task["prompt"]), model, task_id=tid)
            except Exception as exc:  # noqa: BLE001 - 网络/服务异常记为失败
                rows.append(_row(task, r, False, 0, [], [], {}, f"异常:{type(exc).__name__}"))
                continue
            dur = time.monotonic() - t0
            reply = chat.get("reply") or ""
            check = task["check"]
            ok = bool(check(reply)) if callable(check) else False
            tokens = client.token_totals(thread)
            rows.append(_row(task, r, ok, dur, chat.get("tools_used", []),
                             chat.get("step_count", 0), tokens, reply[:200],
                             chat.get("tool_calls", [])))
    return rows


def _row(task, rep, ok, dur, tools, steps, tokens, reply_preview, tool_calls=None) -> Dict[str, Any]:
    return {
        "id": task["id"], "name": task["name"], "repeat": rep,
        "ok": ok, "duration_s": round(dur, 2),
        "tools_used": list(tools), "step_count": steps,
        "tool_calls": list(tool_calls or []),  # 逐次工具调用明细：{name, ok, error}
        "tokens": tokens, "reply_preview": reply_preview,
    }


def aggregate_tool_calls(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """工具调用成功率（BFCL 核心指标）：成功执行数 / 总调用数。

    每个 tool_calls 明细 = 一次工具执行尝试（含引擎锁定拒绝，记为失败）。
    无工具调用的任务（纯知识问答）不计入分母。
    """
    total = sum(len(r.get("tool_calls") or []) for r in rows)
    ok = sum(1 for r in rows for c in (r.get("tool_calls") or []) if c.get("ok"))
    if total == 0:
        return {"tool_calls_total": 0, "tool_calls_ok": 0, "tool_success_rate": None}
    return {"tool_calls_total": total, "tool_calls_ok": ok,
            "tool_success_rate": round(ok / total, 3)}


def compute_consistency(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """同任务 N-run 一致率：每个任务重复跑 N 次，统计结果的可复现性。

    - consistency_rate：N 次结果完全一致（全过或全挂）的任务占比 → 输出确定性
    - pass_all_rate (pass^N)：N 次全过的任务占比 → 可交付稳定性（τ-bench pass^k, k=N）
    仅当存在同 id 多轮（repeat>=2）时有效；否则返回 None。
    """
    from collections import defaultdict
    by_task: Dict[str, List[bool]] = defaultdict(list)
    for r in rows:
        tid = r.get("id")
        if tid is None:
            return None  # 行缺 id（如手工构造的测试行）→ 无法分组
        by_task[tid].append(bool(r.get("ok")))
    tasks = list(by_task.values())
    if not tasks or max(len(v) for v in tasks) < 2:
        return None
    agree = sum(1 for outs in tasks if len(set(outs)) <= 1)
    all_pass = sum(1 for outs in tasks if all(outs))
    n = len(tasks)
    return {
        "task_count": n,
        "consistency_rate": round(agree / n, 3),
        "pass_all_rate": round(all_pass / n, 3),
        "per_task": {tid: {"n": len(outs), "passes": sum(outs),
                           "consistent": len(set(outs)) <= 1, "all_pass": all(outs)}
                     for tid, outs in by_task.items()},
    }


def estimate_cost(tokens: Dict[str, int]) -> float:
    """按 PRICES 估算 ¥ 成本（prompt 中缓存命中部分按命中价）。"""
    prompt = int(tokens.get("prompt_tokens", 0))
    hit = int(tokens.get("cache_hit_tokens", 0))
    miss = max(prompt - hit, 0)
    out = int(tokens.get("completion_tokens", 0))
    return (miss * PRICES["input"] + hit * PRICES["cache_hit"] + out * PRICES["output"]) / 1_000_000


# ============================================================================
# 报告
# ============================================================================
def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(rows)
    if not n:
        return {}
    passed = sum(1 for r in rows if r["ok"])
    avg_dur = sum(r["duration_s"] for r in rows) / n
    avg_tokens = sum((r["tokens"] or {}).get("total_tokens", 0) for r in rows) / n
    cost = sum(estimate_cost(r["tokens"] or {}) for r in rows)
    meta = {
        "tasks": n, "passed": passed, "success_rate": round(passed / n, 3),
        "avg_duration_s": round(avg_dur, 2),
        "avg_total_tokens": round(avg_tokens),
        "total_cost_yuan": round(cost, 4),
    }
    # 工具调用成功率（BFCL 核心指标）
    meta.update(aggregate_tool_calls(rows))
    # 突触因果化干预度量（Tier2：override 是否真提升成功率）
    # 同任务 N-run 一致率（仅 repeat>=2 有效）
    cons = compute_consistency(rows)
    if cons:
        meta["consistency"] = cons
    return meta


def render_markdown(rows: List[Dict[str, Any]], meta: Dict[str, Any]) -> str:
    passed = meta.get("passed", int(round(meta.get("success_rate", 0) * meta["tasks"])))
    lines = [
        "# SynapseAgent 评估基准（eval）",
        "",
        f"> 跑分时间：{meta['ts']} · 模型：{meta['model']} · 任务数：{meta['tasks']}",
        "> 判定：自动 grader（关键词/正则）· 成本估算按 DeepSeek deepseek-chat 官方价",
        "",
        "## 汇总",
        "",
        "| 指标 | 值 |",
        "|---|---|",
        f"| 成功率 | **{meta['success_rate'] * 100:.1f}%**（{passed}/{meta['tasks']}） |",
        f"| 平均耗时 | {meta['avg_duration_s']}s |",
        f"| 平均 token | {meta['avg_total_tokens']} |",
        f"| 估算成本 | ¥{meta['total_cost_yuan']} |",
    ]
    # 工具调用成功率（BFCL 核心指标）
    tsr = meta.get("tool_success_rate")
    tct = meta.get("tool_calls_total", 0)
    if tsr is None:
        lines.append("| 工具调用成功率 | —（本轮无工具调用任务） |")
    else:
        lines.append(
            f"| 工具调用成功率（BFCL） | **{tsr * 100:.1f}%**（{meta['tool_calls_ok']}/{tct} 次调用成功） |")
    # 同任务 N-run 一致率
    cons = meta.get("consistency")
    if cons:
        lines.append(
            f"| 同任务 N-run 一致率 | **{cons['consistency_rate'] * 100:.1f}%**（{cons['task_count']} 任务全一致） |")
        lines.append(
            f"| 可交付稳定率 pass^N | **{cons['pass_all_rate'] * 100:.1f}%**（{cons['task_count']} 任务 N 次全过） |")
    else:
        lines.append("| 同任务 N-run 一致率 | —（需 `--repeat >= 2`） |")
    lines += [
        "",
        "## 分任务",
        "",
        "| 任务 | 结果 | 耗时 | token | 工具 | 步骤 |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        toks = r["tokens"] or {}
        lines.append(
            f"| {r['name']} | {'✅' if r['ok'] else '❌'} | {r['duration_s']}s "
            f"| {toks.get('total_tokens', '-')} | {','.join(r['tools_used']) or '-'} | {r['step_count']} |"
        )
    # N-run 一致性明细（仅 repeat>=2）
    cons = meta.get("consistency")
    if cons:
        lines += [
            "",
            "## 同任务 N-run 一致性",
            "",
            f"> 一致率 = {cons['consistency_rate'] * 100:.1f}%（{cons['task_count']} 任务中 N 次结果全一致的占比）；"
            f"可交付稳定率 pass^N = {cons['pass_all_rate'] * 100:.1f}%（N 次全部通过）",
            "",
            "| 任务 | N 轮 | 通过 | 一致 | 全过 |",
            "|---|---|---|---|---|",
        ]
        name_by_id = {t["id"]: t["name"] for t in EVAL_TASKS}
        for tid, info in cons["per_task"].items():
            lines.append(
                f"| {name_by_id.get(tid, tid)} | {info['n']} | {info['passes']} "
                f"| {'✅' if info['consistent'] else '❌'} | {'✅' if info['all_pass'] else '❌'} |"
            )
    lines.append("")
    lines.append(f"<sub>基准由 `python -m eval.run_eval` 自动生成，结果写入 README「评估基准」段。</sub>")
    lines.append("")
    return "\n".join(lines)


def update_readme(markdown_body: str) -> bool:
    """把基准摘要段写进 README（marker 之间自动刷新）。"""
    if not README_FILE.exists():
        return False
    text = README_FILE.read_text(encoding="utf-8")
    start, end = README_MARK
    section = f"{start}\n\n{markdown_body}\n{end}"
    if start in text and end in text:
        head, _, tail = text.partition(start)
        _, _, tail = tail.partition(end)
        new = head + section + tail
    elif start in text:
        head, _, tail = text.partition(start)
        new = head + section + tail
    else:
        new = text.rstrip() + "\n\n## 评估基准\n\n" + section + "\n"
    README_FILE.write_text(new, encoding="utf-8")
    return True


# ============================================================================
# CLI
# ============================================================================
def main() -> int:
    ap = argparse.ArgumentParser(description="SynapseAgent eval 基准跑分")
    ap.add_argument("--base", default="http://127.0.0.1:8765", help="运行中的实例地址（HTTP 模式）")
    ap.add_argument("--repeat", type=int, default=1, help="每个任务重复次数")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--offline", action="store_true", help="离线 mock（不调 LLM，测框架）")
    ap.add_argument("--no-readme", action="store_true", help="不更新 README")
    args = ap.parse_args()

    client: Any
    if args.offline:
        client = OfflineClient(ok_ids=[t["id"] for t in EVAL_TASKS])
        model = "mock"
    else:
        client = HttpClient(args.base)
        model = args.model

    print(f"开始跑分：{len(EVAL_TASKS)} 任务 × {args.repeat} 轮（model={model}）…")
    rows = run_eval(client, EVAL_TASKS, repeat=args.repeat, model=model)

    # 控制台明细
    for r in rows:
        toks = (r["tokens"] or {}).get("total_tokens", "-")
        print(f"  [{'PASS' if r['ok'] else 'FAIL'}] {r['id']:<14} {r['duration_s']:>5}s tok={toks:<6} "
              f"tools={','.join(r['tools_used']) or '-':<20} reply={r['reply_preview'][:60]!r}")

    meta = summarize(rows)
    meta.update({"ts": datetime.now().strftime("%Y-%m-%d %H:%M"), "model": model,
                 "tasks": len(rows)})
    print("\n=== 汇总 ===")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    # 关键指标速览
    tsr = meta.get("tool_success_rate")
    if tsr is None:
        print(f"\n工具调用成功率：—（无工具调用任务）")
    else:
        print(f"\n工具调用成功率（BFCL 核心）：{tsr * 100:.1f}% "
              f"（{meta['tool_calls_ok']}/{meta['tool_calls_total']} 次调用成功）")
    if meta.get("consistency"):
        c = meta["consistency"]
        print(f"同任务 N-run 一致率：{c['consistency_rate'] * 100:.1f}% · "
              f"可交付稳定率 pass^N：{c['pass_all_rate'] * 100:.1f}%")

    md = render_markdown(rows, meta)
    BENCHMARK_FILE.write_text(md, encoding="utf-8")
    print(f"\n已写入 {BENCHMARK_FILE.relative_to(ROOT)}")
    if not args.no_readme:
        if update_readme(md):
            print(f"已更新 {README_FILE.relative_to(ROOT)} 的「评估基准」段")
        else:
            print("README 不存在，跳过更新")

    failed = meta.get("tasks", 0) - meta.get("passed", 0)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
