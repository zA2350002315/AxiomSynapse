"""固化用户场景：税费计算闭环 + 框架增强（checkpoint_saver 构造参数 / safe_call 别名）。"""
import asyncio

from synapse_agent import MemoryCheckpointSaver, SynapseGraph, SynapseState, ToolRegistry


def run(coro):
    return asyncio.run(coro)


def build_tax_app():
    saver = MemoryCheckpointSaver()
    tools = ToolRegistry()

    @tools.tool
    async def calculate_tax(amount: float) -> str:
        """计算税费，输入的 amount 必须是浮点数或整数"""
        if amount < 0:
            raise ValueError("金额不能为负数！")
        return f"金额 {amount} 的税费为：{amount * 0.2:.2f}"

    # 框架增强 1：SynapseGraph 支持 checkpoint_saver 构造参数（每节点自动落盘）
    app = SynapseGraph(state_schema=SynapseState, checkpoint_saver=saver)

    @app.node("mock_llm")
    async def mock_llm(state):
        state.scratchpad.setdefault("thinking_logs", []).append("<thought>模拟思考</thought>")
        turn = state.scratchpad.get("llm_turns", 0)
        state.scratchpad["llm_turns"] = turn + 1
        if turn == 0:
            state.scratchpad["tool_call"] = {"name": "calculate_tax", "args": {"amount": -100}}
        else:
            state.scratchpad["tool_call"] = {"name": "calculate_tax", "args": {"amount": 500}}
        return state

    @app.node("tool_executor")
    async def tool_executor(state):
        call = state.scratchpad.get("tool_call")
        # 框架增强 2：safe_call = acall 语义别名
        result = await tools.safe_call(call["name"], **call["args"])
        if not result.ok:
            state.error = result.error
        else:
            state.scratchpad["tool_result"] = result.result
            state.error = None
            state.final_output = "税费计算完成！"
        return state

    @app.node("fixer_node")
    async def fixer(state):
        state.scratchpad["fix_prompt"] = f"上次参数错误 ({state.error})，请重新格式化"
        state.error = None
        return state

    @app.router("mock_llm")
    async def r_llm(state):
        return "__END__" if state.final_output else "tool_executor"

    @app.router("tool_executor")
    async def r_tool(state):
        if state.error:
            return "fixer_node"
        if state.final_output:
            return "__END__"
        return "mock_llm"

    @app.router("fixer_node")
    async def r_fixer(state):
        return "mock_llm"

    app.set_entry_point("mock_llm")
    return app, saver


def test_tax_loop_fix_then_success_with_checkpoint():
    app, saver = build_tax_app()
    state = run(app.run(SynapseState(thread_id="tax-001", messages=[{"role": "user", "content": "算税"}])))

    # 完整闭环：LLM → Tool 失败 → Fixer → LLM → Tool 成功 → END
    assert state.step_count == 5
    assert state.final_output == "税费计算完成！"
    assert state.scratchpad["tool_result"] == "金额 500.0 的税费为：100.00"
    assert state.error is None
    assert len(state.scratchpad["thinking_logs"]) == 2
    # 错误信息真实来自工具异常
    assert "金额不能为负数" in state.scratchpad["fix_prompt"]

    # checkpoint_saver 构造参数生效：无需手动挂 hook，已自动落盘
    restored = run(saver.load("tax-001"))
    assert restored is not None
    assert restored.thread_id == "tax-001"
    assert restored.step_count == 5
    assert restored.final_output == "税费计算完成！"


def test_safe_call_is_acall_alias():
    tools = ToolRegistry()

    @tools.tool
    def add(a: int, b: int = 0) -> int:
        """加法。Args:\n        a: 加数。\n        b: 加数。"""
        return a + b

    ok = run(tools.safe_call("add", a=2, b=3))
    assert ok.ok and ok.result == 5
    bad = run(tools.safe_call("add", a="x"))
    assert not bad.ok and "字段[a]" in bad.error


def test_checkpoint_saver_param_optional():
    """不传 checkpoint_saver 时行为与旧版一致。"""
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("a")
    async def a(state):
        state.final_output = 1
        return state

    app.set_entry_point("a")
    state = run(app.run(SynapseState(thread_id="no-ckpt")))
    assert state.final_output == 1 and state.step_count == 1
