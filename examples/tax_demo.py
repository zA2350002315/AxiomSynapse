"""AxiomSynapse 单点测试（修正版）—— 税费计算闭环：LLM → Tool 失败 → Fixer → 重试成功 → Checkpoint

import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

相对原稿的修正：
1. SynapseGraph 现支持 checkpoint_saver 参数（框架增强，构造传入后每节点自动落盘）
2. scratchpad["thinking_logs"] 需 setdefault 初始化（首次为空 dict）
3. 第一次进入 mock_llm 时 step_count 是 0 而非 1（执行前检查/执行后递增）——改用 scratchpad 计数
4. ToolRegistry 提供 safe_call（= acall 别名），调用用 **args 展开关键字参数
5. ToolResult 是 dataclass：用 .ok / .error / .result，不是 dict 的 .get/.data
"""
import asyncio

from synapse_agent import MemoryCheckpointSaver, SynapseGraph, SynapseState, ToolRegistry

# 1. 实例化核心组件
saver = MemoryCheckpointSaver()
tools = ToolRegistry()


# 2. 注册一个测试工具（异步工具同样支持）
@tools.tool
async def calculate_tax(amount: float) -> str:
    """计算税费，输入的 amount 必须是浮点数或整数"""
    if amount < 0:
        raise ValueError("金额不能为负数！")
    return f"金额 {amount} 的税费为：{amount * 0.2:.2f}"


# 3. 初始化图引擎（checkpoint_saver 传入后自动每节点落盘）
app = SynapseGraph(state_schema=SynapseState, checkpoint_saver=saver)


# ==================== 定义 3 个核心 Node ====================

@app.node("mock_llm")
async def mock_llm_node(state: SynapseState) -> SynapseState:
    print("\n🤖 [LLM 节点] 思考与决策中...")

    # 模拟 CoT 思考流隔离（首次初始化列表）
    raw_thought = "<thought>用户想要算税费，第一次故意传负数触发工具校验，观察 Fixer 纠错</thought>"
    state.scratchpad.setdefault("thinking_logs", []).append(raw_thought)

    # 用 scratchpad 计数区分"首次故意出错"与"纠错后重试"
    turn = state.scratchpad.get("llm_turns", 0)
    state.scratchpad["llm_turns"] = turn + 1
    if turn == 0:
        state.scratchpad["tool_call"] = {"name": "calculate_tax", "args": {"amount": -100}}
    else:
        # 纠错后只发正确参数，不在此设 final_output —— 由 tool 执行成功后再结束
        state.scratchpad["tool_call"] = {"name": "calculate_tax", "args": {"amount": 500}}
    return state


@app.node("tool_executor")
async def tool_executor_node(state: SynapseState) -> SynapseState:
    print("🛠️ [Tool 节点] 准备执行工具...")
    call_info = state.scratchpad.get("tool_call")

    # safe_call：参数校验 + 异常捕获，永不抛异常；ToolResult 用 .ok/.error/.result
    result = await tools.safe_call(call_info["name"], **call_info["args"])
    print(f"   ↳ 工具返回: ok={result.ok} error={result.error!r} result={result.result!r}")

    if not result.ok:
        state.error = result.error
    else:
        state.scratchpad["tool_result"] = result.result
        state.error = None
        state.final_output = "税费计算完成！"  # 工具真正执行成功后才收尾
    return state


@app.node("fixer_node")
async def fixer_node(state: SynapseState) -> SynapseState:
    print(f"🚨 [Fixer 节点] 捕获到错误: '{state.error}'，正在自我修正...")
    state.scratchpad["fix_prompt"] = f"上次参数错误 ({state.error})，请重新格式化"
    state.error = None  # 清除错误标识，路由回 LLM
    return state


# ==================== 定义路由与图连接 ====================

@app.router("mock_llm")
async def route_from_llm(state: SynapseState) -> str:
    if state.final_output:
        return "__END__"
    return "tool_executor"


@app.router("tool_executor")
async def route_from_tool(state: SynapseState) -> str:
    if state.error:
        return "fixer_node"  # 出错 → Fixer 纠错
    if state.final_output:
        return "__END__"     # 工具成功且已产出最终结果 → 结束
    return "mock_llm"        # 否则回 LLM 继续


@app.router("fixer_node")
async def route_from_fixer(state: SynapseState) -> str:
    return "mock_llm"  # 修复完后发回 LLM 重新生成


# ==================== 主测试入口 ====================

async def main():
    app.set_entry_point("mock_llm")

    initial_state = SynapseState(
        thread_id="test_session_001",
        messages=[{"role": "user", "content": "帮我计算 500 元的税费"}],
    )

    print("=== 开始运行 AxiomSynapse 单点测试 ===")
    final_state = await app.run(initial_state)

    print("\n=== 测试完成，校验运行结果 ===")
    print(f"1. 最终输出: {final_state.final_output}")
    print(f"2. 隔离的 CoT 思考日志: {final_state.scratchpad.get('thinking_logs')}")
    print(f"3. 最终工具运行结果: {final_state.scratchpad.get('tool_result')}")

    # 4. Checkpoint 读取验证（构造时已传 checkpoint_saver，每节点自动落盘）
    saved_state = await saver.load("test_session_001")
    print(f"4. Checkpoint 读取验证: Thread ID -> {saved_state.thread_id}, "
          f"step={saved_state.step_count}, 消息数={len(saved_state.messages)}")
    assert saved_state.final_output == "税费计算完成！"
    print("   校验通过 ✅")


if __name__ == "__main__":
    asyncio.run(main())
