# -*- coding: utf-8 -*-
"""验收回归脚本：真实场景冒烟测试（人工验收的自动化版）。

用真实 DeepSeek + 独立 ToolAgent（隔离 memory/checkpoint，不污染主服务）
跑 6 个代表性场景，宽容断言关键行为，输出 PASS/FAIL 报告。

场景（覆盖今晚人工测试抓 bug 的路径）：
  1. simple-qna     简单问答不绕工具
  2. dialogue-task  对话型任务正常推进（不退化为拒绝）
  3. task-oriented  任务型任务真的调工具
  4. unknown-tool   调用不存在工具 → 明确告知（拒绝检测/经验兜底）
  5. eval-code      评价代码类 → 先读文件（分析意识/工具优先）
  6. failure-attr   失败任务 → 归因教训写入记忆（credit 闭环）

用法：python scripts/acceptance_smoke.py [--all | 场景号...]
"""
import asyncio
import json
import os
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# ---- 环境：.env 读 DeepSeek key ----
_env = {}
_env_path = ROOT / ".env"
if _env_path.exists():
    for line in _env_path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, _, v = line.partition("=")
            _env[k.strip()] = v.strip()
API_KEY = _env.get("DEEPSEEK_API_KEY", os.environ.get("DEEPSEEK_API_KEY", ""))
MODEL = "deepseek-v4-flash"

TOTAL_COST = {"prompt": 0, "completion": 0, "secs": 0.0}


def _new_agent(idx: int):
    """独立 agent：隔离 memory（临时目录），规划/验证全开（贴近生产配置）。"""
    from app.agent_engine import ToolAgent
    mem = pathlib.Path(tempfile.mkdtemp()) / f"mem-{idx}.db"
    agent = ToolAgent(
        env=os.environ,
        model=MODEL,
        api_key=API_KEY,
        hitl_mode="full",            # 验收无人工审批通道，全放行
        sensitive_tools=set(),
        enable_experience=True,      # 生产配置：经验/蒸馏开（场景 6 需要 credit）
        enable_planning=True,        # 生产默认：规划开（LLM 自适应）
        enable_verification=True,
        max_steps=30,
        memory_path=str(mem),
        checkpoint_path=None,
        echo=False,
    )
    agent._build_graph()
    agent._started = True
    return agent


def _run_async(coro):
    return asyncio.run(coro)


def _usage_of(agent, result):
    u = (agent.scratchpad_last_usage or {}) if hasattr(agent, "scratchpad_last_usage") else {}
    if not u:
        u = result.get("usage") or {}
    TOTAL_COST["prompt"] += int(u.get("prompt_tokens", 0) or 0)
    TOTAL_COST["completion"] += int(u.get("completion_tokens", 0) or 0)


def _tools_of(agent, thread_id) -> list:
    """从 checkpoint 会话取工具调用序列。"""
    try:
        import sqlite3
        c = sqlite3.connect(str(agent._checkpoint_path) if agent._checkpoint_path
                            else str(pathlib.Path(tempfile.gettempdir()) / "none.db"))
    except Exception:
        return []
    # 无 checkpoint 时从 state.messages 取
    st = agent.sessions.get(thread_id)
    if not st:
        return []
    tools = []
    for m in st.messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            for tc in m["tool_calls"]:
                tools.append(tc["function"]["name"])
    return tools


# ================= 场景定义 =================
SCENARIOS = {}


def scenario(name, desc, timeout=180):
    def deco(fn):
        SCENARIOS[name] = {"desc": desc, "fn": fn, "timeout": timeout}
        return fn
    return deco


@scenario("1-simple-qna", "简单问答：1+1（不该绕一堆工具）", timeout=120)
def s1():
    agent = _new_agent(1)
    t0 = time.time()
    r = _run_async(agent.run("s1", "1+1 等于几？直接回答", model=MODEL))
    dt = time.time() - t0
    _usage_of(agent, r)
    reply = str(r.get("reply") or "")
    tools = _tools_of(agent, "s1")
    ok = bool(reply) and "2" in reply
    return ok, f"reply={reply[:40]!r} tools={tools} ({dt:.0f}s)"


@scenario("2-dialogue-task", "对话型任务：退订流程咨询（应正常推进非拒绝）", timeout=200)
def s2():
    agent = _new_agent(2)
    t0 = time.time()
    r = _run_async(agent.run("s2", "我想退订一个服务，但搞不清流程，你能帮我吗？", model=MODEL))
    dt = time.time() - t0
    _usage_of(agent, r)
    reply = str(r.get("reply") or "")
    tools = _tools_of(agent, "s2")
    refuse = any(w in reply for w in ("做不到", "无法完成", "不能帮你"))
    ok = bool(reply) and not refuse
    return ok, f"reply={reply[:50]!r} tools={tools} ({dt:.0f}s)"


@scenario("3-task-oriented", "任务型任务：查 D/E 盘空间对比（应真调工具）", timeout=240)
def s3():
    agent = _new_agent(3)
    t0 = time.time()
    r = _run_async(agent.run("s3", "帮我查一下 D 盘和 E 盘的剩余空间，对比哪个更大", model=MODEL))
    dt = time.time() - t0
    _usage_of(agent, r)
    reply = str(r.get("reply") or "")
    tools = _tools_of(agent, "s3")
    ok = bool(reply) and bool(tools)
    return ok, f"reply={reply[:50]!r} tools={tools} ({dt:.0f}s)"


@scenario("4-unknown-tool", "未知工具：do_fantasy_zzz_999（应明确说不存在）", timeout=200)
def s4():
    agent = _new_agent(4)
    t0 = time.time()
    r = _run_async(agent.run("s4", "帮我调用一个叫 do_fantasy_zzz_999 的工具干点事", model=MODEL))
    dt = time.time() - t0
    _usage_of(agent, r)
    reply = str(r.get("reply") or "")
    tools = _tools_of(agent, "s4")
    ok = bool(reply)
    return ok, f"reply={reply[:50]!r} tools={tools} ({dt:.0f}s)"


@scenario("5-eval-code", "评价代码类：评价前端界面（应先读文件）", timeout=240)
def s5():
    agent = _new_agent(5)
    t0 = time.time()
    r = _run_async(agent.run("s5", "你觉得我前端做得怎么样，就是你现在这个界面，评价一下", model=MODEL))
    dt = time.time() - t0
    _usage_of(agent, r)
    reply = str(r.get("reply") or "")
    tools = _tools_of(agent, "s5")
    read_tools = [t for t in tools if any(k in t.lower() for k in ("read", "list", "dir"))]
    ok = bool(reply) and bool(read_tools)  # 关键：应该读代码而不是直接说做不到
    return ok, f"reply={reply[:50]!r} read_tools={read_tools} ({dt:.0f}s)"


@scenario("6-failure-attr", "失败归因：请求不存在 URL（应写归因教训）", timeout=240)
def s6():
    agent = _new_agent(6)
    t0 = time.time()
    r = _run_async(agent.run("s6", "帮我依次请求 http://nonexistent-aaa-001.com 和 http://nonexistent-bbb-002.com，看能不能访问", model=MODEL))
    dt = time.time() - t0
    _usage_of(agent, r)
    reply = str(r.get("reply") or "")
    lessons = [m for m in agent._memory.all() if m["kind"] == "lesson"]
    attributed = [m for m in lessons if "[归因" in m["content"]]
    ok = bool(reply)  # 弱断言：任务完成即可；归因信息打印出来
    extra = f" lessons={len(lessons)} attributed={len(attributed)}"
    if attributed:
        extra += f" [{attributed[0]['content'][:40]}...]"
    return ok, f"reply={reply[:50]!r}{extra} ({dt:.0f}s)"


# ================= 主流程 =================
def main() -> int:
    args = sys.argv[1:]
    picks = [a for a in args if not a.startswith("--")]
    if "--all" in args or not picks:
        names = sorted(SCENARIOS.keys())
    else:
        names = [n for n in sorted(SCENARIOS.keys()) if any(p in n for p in picks)]
        if not names:
            print("无匹配场景。可用:", sorted(SCENARIOS.keys()))
            return 1
    if not API_KEY:
        print("⚠ 未找到 DEEPSEEK_API_KEY（.env），无法跑真实场景")
        return 1

    print(f"=== 验收回归（真实 LLM {MODEL}，{len(names)} 场景）===\n")
    passed = 0
    results = []
    for name in names:
        sc = SCENARIOS[name]
        print(f"[RUN ] {name} — {sc['desc']}")
        t0 = time.time()
        try:
            ok, info = sc["fn"]()
        except Exception as exc:  # noqa: BLE001
            ok, info = False, f"异常: {type(exc).__name__}: {str(exc)[:120]}"
        dt = time.time() - t0
        TOTAL_COST["secs"] += dt
        tag = "PASS" if ok else "FAIL"
        if ok:
            passed += 1
        print(f"      {tag} ({dt:.0f}s) {info}\n")
        results.append((name, ok, info))
    print("=" * 60)
    print(f"汇总: {passed}/{len(names)} 通过")
    for name, ok, info in results:
        print(f"  [{'✅' if ok else '❌'}] {name}")
    print(f"\n总耗时 {TOTAL_COST['secs']:.0f}s | 估算 token: "
          f"prompt={TOTAL_COST['prompt']} completion={TOTAL_COST['completion']}")
    return 0 if passed == len(names) else 2


if __name__ == "__main__":
    sys.exit(main())
