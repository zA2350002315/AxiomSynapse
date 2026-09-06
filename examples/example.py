"""SynapseAxiom 完整演示：LLM 推理 → 检错 → 修复 → 成功 的循环纠错流程。

import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

运行：python example.py
"""
import asyncio

from synapse_agent import ContextCompressor, SynapseGraph, SynapseState


def build_initial_state(thread_id: str) -> SynapseState:
    """预置一段历史对话，演示进入 LLM 节点前的上下文裁剪。"""
    history = []
    for i in range(8):
        history.append({"role": "user", "content": f"历史问题 {i}"})
        history.append({"role": "assistant", "content": f"历史回答 {i}"})
    return SynapseState(
        thread_id=thread_id,
        messages=[{"role": "system", "content": "你是 SynapseAxiom 演示助手"}] + history,
    )


def main() -> None:
    app = SynapseGraph(
        state_schema=SynapseState,
        compressor=ContextCompressor(max_turns=3),  # 只保留 System + 最近 3 轮
    )

    @app.node("llm_reason", compress=True, max_retries=2)
    async def llm_reason(state: SynapseState) -> SynapseState:
        attempts = state.scratchpad.get("attempts", 0) + 1
        state.scratchpad["attempts"] = attempts
        print(f"[llm_reason] 第 {attempts} 次推理（进入时消息数 {len(state.messages)}）...")
        if attempts < 3:
            state.scratchpad["last_answer"] = "WRONG"  # 模拟识别到错误
        else:
            state.final_output = f"答案正确（第 {attempts} 次修正后）"
        return state

    @app.router("llm_reason")
    async def route_after_reason(state: SynapseState) -> str:
        return "__END__" if state.final_output else "fix_node"

    @app.node("fix_node")
    async def fix_node(state: SynapseState) -> SynapseState:
        state.scratchpad["fixed_count"] = state.scratchpad.get("fixed_count", 0) + 1
        print(f"[fix_node] 第 {state.scratchpad['fixed_count']} 次修正上次输出")
        return state

    @app.on_node_start
    async def log_start(node: str, state: SynapseState) -> None:
        print(f"  → 进入节点 [{node}]（step={state.step_count}）")

    app.set_entry_point("llm_reason")
    app.add_edge("fix_node", "llm_reason")

    state = asyncio.run(app.run(build_initial_state("demo-1")))

    print("\n===== 运行结果 =====")
    print("final_output :", state.final_output)
    print("step_count   :", state.step_count)
    print("fixed_count  :", state.scratchpad.get("fixed_count"))
    print("裁剪归档条数  :", len(state.scratchpad.get("archived_messages", [])))


if __name__ == "__main__":
    main()
