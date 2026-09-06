"""
示例 2：工具调用

演示如何使用 SynapseAgent 的工具系统，包括内置工具和自定义工具。
"""
import asyncio
from app.agent_engine import ToolAgent
from synapse_agent.tools import ToolRegistry


# 注册自定义工具
def calculate_bmi(weight_kg: float, height_m: float) -> str:
    """计算 BMI 指数。"""
    if height_m <= 0 or weight_kg <= 0:
        return "错误：体重和身高必须大于 0"

    bmi = weight_kg / (height_m ** 2)

    if bmi < 18.5:
        category = "偏瘦"
    elif bmi < 24:
        category = "正常"
    elif bmi < 28:
        category = "偏胖"
    else:
        category = "肥胖"

    return f"BMI: {bmi:.1f}\n分类: {category}\n建议: {'保持健康生活方式' if category == '正常' else '咨询医生制定健康计划'}"


async def main():
    # 创建 Agent
    agent = ToolAgent()

    # 注册自定义工具
    agent.registry.register(
        name="calculate_bmi",
        func=calculate_bmi,
        description="计算 BMI（身体质量指数），输入体重（千克）和身高（米）",
        parameters={
            "type": "object",
            "properties": {
                "weight_kg": {"type": "number", "description": "体重（千克）"},
                "height_m": {"type": "number", "description": "身高（米）"},
            },
            "required": ["weight_kg", "height_m"],
        },
    )

    # 列出所有可用工具
    print("=== 可用工具 ===")
    tools = agent.registry.list_tools()
    for tool in tools[:10]:  # 只显示前 10 个
        print(f"  - {tool.name}: {tool.description[:50]}...")
    print(f"  ... 共 {len(tools)} 个工具")
    print()

    # 使用自定义工具
    print("=== 使用自定义工具计算 BMI ===")
    result = await agent.run(
        thread_id="tool-demo",
        message="我体重 70 公斤，身高 1.75 米，请帮我计算 BMI",
    )
    print("回复:", result["reply"])
    print("使用的工具:", result.get("tools_used", []))
    print()

    # 使用 HTTP 工具
    print("=== 使用 HTTP 工具获取数据 ===")
    result = await agent.run(
        thread_id="tool-demo",
        message="请访问 https://httpbin.org/get 并告诉我返回了什么",
    )
    print("回复:", result["reply"][:200], "..." if len(result["reply"]) > 200 else "")
    print("使用的工具:", result.get("tools_used", []))


if __name__ == "__main__":
    asyncio.run(main())
