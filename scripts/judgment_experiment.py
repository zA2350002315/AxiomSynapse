"""判决实验（Agent 即编译器范式的结案陈词）。

真实任务：memory-tidy（调度器每日 04:00 的真实 automation）。
流程：手写工件 → register_program（验收门通电首跑）→ loop 基线 ×B（真摊销分母，
run_baseline 记到 ledger 的 loop:<pid> 标签）→ 程序 ×N（@program 直呼语义）→
ledger.amortize() 出摊销曲线与交叉点。

判决标准（2026-09-05 与用户约定）：
- 交叉点 ≤ 5 次执行 → 范式转正（README 写入主张 + 打开 SA_PROGRAM_ROUTING）；
- 交叉点 > 10 或程序跑挂 → 范式降级为实验功能，账本数据回哺现有 loop。

用法：python scripts/judgment_experiment.py --baseline 2 --runs 5
真实 LLM 调用（deepseek-v4-flash），预估总消耗 <100k token。
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# .env → os.environ（与服务器启动等效；不覆盖已有环境变量）
_env = ROOT / ".env"
if _env.exists():
    for _line in _env.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _, _v = _line.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip())

from app.agent_engine import ToolAgent  # noqa: E402
from app.program.runner import ProgramRunner  # noqa: E402

PROMPT = ("调用 memory_tidy() 做记忆体检（当前为观察模式，只报告不改库），"
          "然后用一句话汇报结果：库内多少条、多少组近重复、多少条陈旧。"
          "如果报告里出现 preference 类或带 [突触捷径] 标签的条目，明确提醒我人工复核。")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", type=int, default=2, help="loop 基线运行次数（真摊销分母）")
    ap.add_argument("--runs", type=int, default=5, help="程序运行次数")
    ap.add_argument("--model", default="", help="留空 = models.json 默认（ark/glm-5.3-flash，方舟 Plan 端点免密钥）")
    args = ap.parse_args()

    from app.models_config import configured_default_model
    _model = args.model or configured_default_model()
    print(f"[exp] 实验模型: {_model}")
    agent = ToolAgent(
        model=_model,
        api_key=os.environ.get("DEEPSEEK_API_KEY"),
        echo=False,
        enable_planning=False,
        max_steps=24,
    )
    agent._build_graph()   # 基线 loop 需要默认图已建（否则 _run_impl 静默返回未初始化）

    # 路由 spy：记录每次 LLM 调用的 model 实参（诊断模型解析漂移）
    _orig_chat = type(agent.router).chat

    async def _chat_spy(self, messages, model=None, **kw):
        print(f"[SPY] chat model={model!r} n={len(messages)}", flush=True)
        return await _orig_chat(self, messages, model=model, **kw)

    type(agent.router).chat = _chat_spy
    runner = ProgramRunner.load(ROOT / "programs" / "memory-tidy-report.json")
    pid = agent.register_program(runner.artifact)
    routable = pid in agent._routable_programs
    print(f"[exp] 程序已注册: {pid}（验收门通过、可自动路由 = {routable}）")
    if not routable:
        print("[exp] ⚠ 验收门未过——实验终止（fail-closed 生效，这本身就是验证）")
        return

    # 线程 ID 必须唯一：复用历史线程名会让 restore_session 复活旧 scratchpad
    # （残留预算计数/消息历史），导致模型解析漂移等诡异行为——每次实验全新 ID。
    import uuid
    _suf = uuid.uuid4().hex[:6]

    async def go() -> None:
        for i in range(args.baseline):
            r = await agent.run_baseline(pid, f"exp-base-{_suf}-{i}", PROMPT)
            print(f"[exp] loop 基线 #{i + 1}/{args.baseline}: reply={str(r.get('reply'))[:70]!r}")
        for i in range(args.runs):
            r = await agent._exec_program(pid, f"exp-prog-{_suf}-{i}", PROMPT)
            print(f"[exp] 程序运行 #{i + 1}/{args.runs}: reply={str(r.get('reply'))[:70]!r} "
                  f"error={r.get('error')!r}")

    asyncio.run(go())

    curve = agent.ledger.amortize(pid)
    print("\n===== 摊销曲线 =====")
    print(json.dumps(curve, indent=2, ensure_ascii=False))
    cross = curve.get("crossover_run")
    if curve.get("baseline_estimated"):
        print("\n[判决] ⚠ 无真实 loop 基线，曲线不可信（baseline_estimated=True）")
    elif cross:
        verdict = "范式转正（交叉点 ≤5）" if cross <= 5 else "交叉点 >5——按约定评估是否降级"
        print(f"\n[判决] 交叉点 = 第 {cross} 次执行 → {verdict}")
    else:
        print("\n[判决] 程序曲线未在观测窗口内追平 loop——范式本次未过")


if __name__ == "__main__":
    main()
