"""
示例 1：简单对话

演示如何使用 SynapseAxiom 进行基本对话。
"""
import asyncio
from app.agent_engine import ToolAgent


async def main():
    # 创建 Agent
    agent = ToolAgent()

    # 第一轮对话
    print("=== 第一轮对话 ===")
    result = await agent.run(
        thread_id="demo-session",
        message="你好，请介绍一下你自己",
    )
    print("回复:", result["reply"])
    print("使用的工具:", result.get("tools_used", []))
    print()

    # 第二轮对话（Agent 会记住上下文）
    print("=== 第二轮对话 ===")
    result = await agent.run(
        thread_id="demo-session",
        message="我刚才问了什么？",
    )
    print("回复:", result["reply"])
    print()

    # 新会话（不共享上下文）
    print("=== 新会话 ===")
    result = await agent.run(
        thread_id="new-session",
        message="我刚才问了什么？",
    )
    print("回复:", result["reply"])


if __name__ == "__main__":
    asyncio.run(main())
