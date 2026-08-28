"""HITL 审批流演示：敏感工具（发送邮件）挂起 → 人类审批 → 继续流转。

import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

运行::

    python approval_demo.py          # 交互式：输入 approve / 修正意见 / reject
    python approval_demo.py --auto   # 自动 approve（用于快速演示）

流程::

    llm_node → router 检测敏感工具 → approval_node(挂起, 落盘 SQLite)
    → 人类审批 → resume → tool_node 执行（修正意见可覆盖参数）→ END
"""
import asyncio
import sys

from synapse_agent import HumanApprovalNode, SQLiteCheckpointSaver, SynapseGraph, SynapseState, ToolRegistry

SENSITIVE = {"send_email"}


async def main() -> None:
    saver = SQLiteCheckpointSaver("approval_checkpoints.db")
    registry = ToolRegistry()

    @registry.tool
    async def send_email(to: str, subject: str, body: str = "") -> dict:
        """发送邮件。Args:\n        to: 收件人邮箱。\n        subject: 邮件主题。\n        body: 正文（可选）。"""
        return {"sent": True, "to": to, "subject": subject}

    app = SynapseGraph(state_schema=SynapseState, checkpoint_saver=saver)
    app.add_node("approval_node", HumanApprovalNode(task="tool_approval"))

    @app.node("llm_node")
    async def llm_node(state: SynapseState) -> SynapseState:
        state.scratchpad["tool_call"] = {
            "action": "send_email",
            "args": {"to": "boss@example.com", "subject": "申请涨薪"},
        }
        return state

    @app.router("llm_node")
    async def route_llm(state: SynapseState) -> str:
        if state.scratchpad.get("tool_call", {}).get("action") in SENSITIVE:
            return "approval_node"  # 路由检测到敏感工具 → 先审批
        return "tool_node"

    @app.node("tool_node")
    async def tool_node(state: SynapseState) -> SynapseState:
        call = state.scratchpad.pop("tool_call")
        note = state.scratchpad.get("approval_note")
        if note:  # 人类修正意见覆盖参数
            call["args"]["subject"] = f"[修正] {note}"
        res = await registry.acall(call["action"], **call["args"])
        state.scratchpad["tool_result"] = res.result
        state.final_output = res.result
        return state

    @app.router("approval_node")
    async def route_approval(state: SynapseState) -> str:
        return "tool_node" if state.error is None else "__END__"

    app.set_entry_point("llm_node")

    thread = SynapseState(
        thread_id="hitl-demo",
        messages=[{"role": "user", "content": "帮我给老板发一封涨薪申请邮件"}],
    )

    print("=== HITL 演示：敏感工具审批（Interrupt 挂起）===")
    state = await app.run(thread)

    intr = state.scratchpad["_interrupt"]
    print("\n[⏸ 挂起] 路由检测到敏感工具，已写入 SQLite checkpoint：")
    print(f"   任务     : {intr['task']}")
    print(f"   工具调用 : {intr['payload']['tool_call']}")
    print(f"   用户消息 : {intr['payload']['last_user_msg']}")
    print(f"   thread   : {state.thread_id} · 恢复点={state.next_node}")

    if "--auto" in sys.argv:
        decision, note = "approve", "内容没问题，发吧"
        print(f"\n[--auto] 自动审批 → approve（修正意见：{note}）")
    else:
        raw = input("\n请输入审批 [approve / 修正意见 / reject]: ").strip() or "approve"
        if raw == "reject":
            decision, note = "reject", "先别发"
        elif raw == "approve":
            decision, note = "approve", None
        else:
            decision, note = "approve", raw

    final = await app.resume(state, decision=decision, note=note)

    print("\n=== 审批结果 ===")
    if final.error:
        print(f"   被拒绝: {final.error}")
    else:
        print(f"   执行结果: {final.scratchpad.get('tool_result')}")
        print(f"   修正意见: {final.scratchpad.get('approval_note')!r}")
    print(f"   最终输出: {final.final_output}")
    print(f"   总步数  : {final.step_count}")


if __name__ == "__main__":
    asyncio.run(main())
