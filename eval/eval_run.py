"""Eval 运行器：跑 golden set → 客观评分（关键词/工具调用检查）→ 可选 LLM-as-judge → 报告。

用法：
    python eval/eval_run.py                  # 跑全部任务 + 客观评分
    python eval/eval_run.py --task db_query  # 只跑单个任务
    python eval/eval_run.py --judge          # 追加 LLM-as-judge 1-5 分

报告输出：eval/report.json（机器可读）+ 控制台摘要。
"""
import argparse
import asyncio
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.mcp_servers import load_env  # noqa: E402
from app.agent_engine import ToolAgent  # noqa: E402
from app.memory_store import MemoryStore  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent


def load_tasks() -> list:
    return json.loads((EVAL_DIR / "tasks.json").read_text(encoding="utf-8"))


def score_task(task: dict, reply: str, tools_used: list, step_count: int = 0) -> dict:
    """客观评分：keywords / min_len / require_tools / forbid_tools / min_tool_calls / min_steps / english_reply。"""
    exp = task.get("expect", {})
    items = {}
    reply = reply or ""

    kws = [k for k in exp.get("keywords", []) if k]
    if kws:
        hit = all(k.lower() in reply.lower() for k in kws)
        items["keywords"] = hit
        items["keywords_detail"] = {k: (k.lower() in reply.lower()) for k in kws}
    if exp.get("min_len"):
        items["min_len"] = len(reply) >= exp["min_len"]
    if exp.get("min_tool_calls"):
        items["min_tool_calls"] = len(tools_used) >= exp["min_tool_calls"]
    if exp.get("min_steps"):
        items["min_steps"] = step_count >= exp["min_steps"]
    if exp.get("english_reply"):
        en = len(re.findall(r"[a-zA-Z]", reply))
        cn = len(re.findall(r"[\u4e00-\u9fff]", reply))
        items["english_reply"] = en >= 20 and en > cn * 2  # 以英文为主

    for t in exp.get("require_tools", []):
        ok = any(t in (tu or "") for tu in tools_used)
        items[f"tool:{t}"] = ok
    for t in exp.get("forbid_tools", []):
        ok = not any(t in (tu or "") for tu in tools_used)
        items[f"no_tool:{t}"] = ok

    passed = all(v is True for k, v in items.items() if k != "keywords_detail")
    return {"pass": passed, "items": items}


async def run_one(agent: ToolAgent, task: dict, timeout: float = 90.0, rep: int = 1) -> dict:
    """执行任务：先 setup（预置记忆/多轮历史），再跑主轮。rep 用于 N-run 隔离（独立 thread）。"""
    tid = f"eval-{task['id']}-r{rep}-{uuid.uuid4().hex[:4]}"
    # 预置长期记忆（记忆依赖类任务）
    for m in task.get("setup_memories", []):
        agent._memory.add(m.get("kind", "fact"), m.get("content", ""), int(m.get("importance", 3)))
    # 预置多轮历史（长对话类任务）
    history = task.get("history", [])
    if history:
        from synapse_agent import SynapseState
        agent.sessions[tid] = SynapseState(
            thread_id=tid, messages=list(history), max_steps=agent.max_steps
        )
    t0 = time.monotonic()
    try:
        result = await asyncio.wait_for(
            agent.run(tid, task["prompt"]), timeout=timeout
        )
        if result.get("pending"):
            return {"error": "触发审批挂起（eval 任务不应含敏感操作）", "dur": time.monotonic() - t0}
        return {
            "reply": result.get("reply", ""),
            "tools_used": result.get("tools_used", []),
            "tool_calls": result.get("tool_calls", []),  # 逐次调用明细：工具调用成功率统计源
            "step_count": result.get("step_count", 0),
            "dur": round(time.monotonic() - t0, 2),
        }
    except asyncio.TimeoutError:
        return {"error": f"超时（>{timeout}s）", "dur": timeout}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}", "dur": round(time.monotonic() - t0, 2)}


async def judge_reply(agent: ToolAgent, task: dict, reply: str) -> dict:
    """LLM-as-judge：按任务意图给 1-5 分 + 一句理由（可选，独立 system 不污染结果）。"""
    if not reply:
        return {"judge_score": 1, "judge_reason": "无回复"}
    sys_p = (
        "你是严格的评测员。评估助手回答是否满足用户请求：切题、准确、信息完整、不过度调用工具。"
        "只输出 JSON：{\"score\": 1-5, \"reason\": 一句话}。"
    )
    user_p = f"用户请求：{task['prompt']}\n助手回复：{reply[:800]}"
    try:
        r = await agent.router.chat(
            [{"role": "system", "content": sys_p},
             {"role": "user", "content": user_p}],
            model=agent.model,
        )
        m = re.search(r"\{.*\}", r.content or "", re.S)
        if m:
            d = json.loads(m.group(0))
            return {"judge_score": int(d.get("score", 1)), "judge_reason": str(d.get("reason", ""))[:80]}
        return {"judge_score": 1, "judge_reason": "judge 输出非 JSON"}
    except Exception as exc:  # noqa: BLE001
        return {"judge_score": 1, "judge_reason": f"judge 失败: {exc}"[:80]}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", default=None, help="只跑指定 id（子串匹配）")
    ap.add_argument("--judge", action="store_true", help="追加 LLM-as-judge 评分")
    ap.add_argument("--which", default="filesystem", help="启动的工具组（默认 filesystem，够 eval 用）")
    ap.add_argument("--repeat", type=int, default=1, help="每个任务重复次数（>1 时统计 N-run 一致性）")
    args = ap.parse_args()

    for k, v in load_env().items():
        os.environ.setdefault(k, v)

    tasks = load_tasks()
    if args.task:
        tasks = [t for t in tasks if args.task in t["id"]]
    if not tasks:
        print("no matching tasks"); sys.exit(1)

    print(f"=== Eval 开始：{len(tasks)} 个任务 (which={args.which}) ===")
    # eval 用独立临时记忆库：不读生产记忆、不被记忆注入干扰、不写入生产库
    eval_mem = MemoryStore(str(EVAL_DIR / ".eval_mem.db"))
    agent = ToolAgent(
        api_key=os.environ.get("DEEPSEEK_API_KEY", ""), which=args.which,
        memory=eval_mem,
        enable_experience=False,  # eval 隔离：不吸收经验（异步写入会跨任务污染记忆库）
        sensitive_tools=set(),  # eval 是受控环境：放行敏感工具（code_exec/db_execute），否则任务挂审批
    )
    await agent.start(args.which)
    print(f"引擎就绪，注册 {len(agent.registry.list_tools())} 个工具")

    results = []
    for i, task in enumerate(tasks, 1):
        for rep in range(1, args.repeat + 1):
            eval_mem.clear()  # 任务间记忆隔离：setup 记忆不串扰下一任务
            tag = f"[{i}/{len(tasks)}]" + (f" · run{rep}" if args.repeat > 1 else "")
            print(f"\n{tag} {task['id']} · {task['name']}")
            print(f"  提示: {task['prompt'][:60]}")
            out = await run_one(agent, task, rep=rep)
            if "error" in out:
                print(f"  ✗ 运行失败: {out['error']}")
                results.append({"id": task["id"], "name": task["name"], "repeat": rep, "pass": False,
                                "ok": False,
                                "error": out["error"], "dur": out.get("dur"), "tools_used": [],
                                "tool_calls": []})
                continue
            sc = score_task(task, out["reply"], out["tools_used"], out.get("step_count", 0))
            if args.judge:
                out.update(await judge_reply(agent, task, out["reply"]))
            out.update(sc)
            out["id"] = task["id"]
            out["name"] = task["name"]
            out["repeat"] = rep
            out["ok"] = sc["pass"]  # 兼容 run_eval 的 compute_consistency（读 "ok"）
            results.append(out)
            flag = "PASS" if sc["pass"] else "FAIL"
            print(f"  {flag} | reply: {(out['reply'] or '')[:80]!r}")
            print(f"  tools: {out['tools_used']} | steps: {out['step_count']} | {out['dur']}s")
            if not sc["pass"]:
                fails = [k for k, v in sc["items"].items() if v is not True and k != "keywords_detail"]
                print(f"  未达标: {fails}")

    # 指标聚合（复用 run_eval 的统计口径，保证两套 harness 一致）
    from eval.run_eval import aggregate_tool_calls, compute_consistency
    n_pass = sum(1 for r in results if r.get("pass"))
    tc = aggregate_tool_calls(results)
    cons = compute_consistency(results)
    print(f"\n=== 汇总：{n_pass}/{len(results)} 通过 ===")
    for r in results:
        print(f"  {'✓' if r.get('pass') else '✗'} {r['id']} run{r.get('repeat', 1)}  {r.get('judge_score', '')}")
    if tc["tool_success_rate"] is None:
        rate_str = "—（无工具调用）"
    else:
        rate_str = f"{tc['tool_success_rate'] * 100:.1f}% ({tc['tool_calls_ok']}/{tc['tool_calls_total']})"
    print(f"\n工具调用成功率（BFCL 核心）：{rate_str}")
    if cons:
        print(f"同任务 N-run 一致率：{cons['consistency_rate'] * 100:.1f}% · "
              f"可交付稳定率 pass^N：{cons['pass_all_rate'] * 100:.1f}%")
    report = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(results), "passed": n_pass,
        "pass_rate": round(n_pass / len(results) * 100, 1) if results else 0,
        "tool_call_success_rate": tc["tool_success_rate"],
        "tool_calls_total": tc["tool_calls_total"],
        "tool_calls_ok": tc["tool_calls_ok"],
        "consistency": cons,
        "results": results,
    }
    (EVAL_DIR / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n报告已写入 eval/report.json")
    sys.exit(0 if n_pass == len(results) else 2)


if __name__ == "__main__":
    asyncio.run(main())
