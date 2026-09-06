"""Golden Set 评测入口（使用 app.eval 评估框架）。

用法：
    python scripts/run_golden.py --min-pass 0.8

需要环境变量 ARK_API_KEY。
"""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

# 确保项目根目录在 path 中
sys.path.insert(0, str(Path(__file__).parent.parent))


def create_golden_dataset():
    """创建 Golden Set 测试数据集。"""
    from app.eval import EvalDataset, EvalSample

    dataset = EvalDataset(name="golden", version="1.0.0")

    # 基础对话
    dataset.add_sample(EvalSample(
        id="basic_1",
        input="你好，请用一句话介绍你自己",
        expected_output="AI助手",
        category="basic",
    ))
    dataset.add_sample(EvalSample(
        id="basic_2",
        input="1+1等于几",
        expected_output="2",
        category="basic",
    ))

    # 工具调用
    dataset.add_sample(EvalSample(
        id="tool_1",
        input="当前时间是什么",
        expected_output="时间",
        category="tool",
    ))

    # 推理
    dataset.add_sample(EvalSample(
        id="reason_1",
        input="如果所有的猫都是动物，所有的动物都需要水，那么猫需要水吗？",
        expected_output="需要",
        category="reasoning",
    ))

    return dataset


async def run_agent(query: str) -> str:
    """调用真实 agent 运行查询。"""
    from app.server import create_app
    import httpx

    # 启动服务器（在子进程中）
    # 这里简化：直接调用 agent
    from app.integration import get_agent
    agent = get_agent()
    if agent is None:
        return "agent not ready"

    result = await agent.run("golden-" + str(int(time.time())), query)
    return result.get("reply", "")


def main():
    parser = argparse.ArgumentParser(description="Golden Set 评测")
    parser.add_argument("--min-pass", type=float, default=0.8, help="通过率门禁")
    args = parser.parse_args()

    api_key = os.environ.get("ARK_API_KEY", "")
    if not api_key:
        print("::notice::ARK_API_KEY 未配置，跳过 Golden Set（不阻塞 CI）")
        return 0

    print(f"启动 Golden Set 评测，min_pass={args.min_pass}")

    from app.eval import run_evaluation, create_scorer

    dataset = create_golden_dataset()
    scorer = create_scorer("rule")

    def agent_fn(query: str) -> str:
        return asyncio.run(run_agent(query))

    report = run_evaluation(
        agent_fn=agent_fn,
        dataset=dataset,
        scorer=scorer,
    )

    # 保存报告
    report_dir = Path("eval")
    report_dir.mkdir(exist_ok=True)
    report_path = report_dir / f"report_{int(time.time())}.json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report.to_dict(), f, ensure_ascii=False, indent=2)

    print(f"\n评估完成，报告已保存到 {report_path}")
    print(f"准确率: {report.metrics.accuracy:.2%}")
    print(f"工具调用成功率: {report.metrics.tool_call_success_rate:.2%}")
    print(f"平均步数: {report.metrics.avg_steps:.2f}")
    print(f"平均延迟: {report.metrics.avg_latency:.2f}s")

    if report.metrics.accuracy < args.min_pass:
        print(f"::error::通过率 {report.metrics.accuracy:.2%} 低于门禁 {args.min_pass:.0%}")
        return 1

    print(f"通过门禁（{report.metrics.accuracy:.2%} >= {args.min_pass:.0%}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
