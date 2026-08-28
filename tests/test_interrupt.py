"""HITL（Human-in-the-loop）Interrupt 挂起机制测试：

敏感工具 → 路由跳审批节点 → InterruptSignal 挂起（checkpoint 落盘）
→ 人类 Approve / 修正意见 / Reject → resume 从挂起点继续流转。
"""
import asyncio

import pytest

from synapse_agent import (
    HumanApprovalNode,
    InterruptSignal,
    SQLiteCheckpointSaver,
    SynapseGraph,
    SynapseState,
    ToolRegistry,
)

SENSITIVE = {"send_email"}


def run(coro):
    return asyncio.run(coro)


def build_approval_app():
    """敏感工具（发邮件）审批流：llm → [敏感] approval → tool → END。"""
    saver = SQLiteCheckpointSaver(":memory:")
    registry = ToolRegistry()

    @registry.tool
    async def send_email(to: str, subject: str, body: str = "") -> dict:
        """发送邮件。Args:\n        to: 收件人。\n        subject: 主题。\n        body: 正文。"""
        return {"sent": True, "to": to, "subject": subject}

    app = SynapseGraph(state_schema=SynapseState, checkpoint_saver=saver)
    app.add_node("approval_node", HumanApprovalNode(task="tool_approval"))

    @app.node("llm_node")
    async def llm_node(state):
        state.scratchpad["tool_call"] = {
            "action": "send_email",
            "args": {"to": "boss@x.com", "subject": "涨薪申请"},
        }
        return state

    @app.router("llm_node")
    async def route_llm(state):
        if state.scratchpad.get("tool_call", {}).get("action") in SENSITIVE:
            return "approval_node"  # 路由检测到敏感工具 → 先审批
        return "tool_node"

    @app.node("tool_node")
    async def tool_node(state):
        call = state.scratchpad.pop("tool_call")
        note = state.scratchpad.get("approval_note")
        if note:  # 人类修正意见可覆盖参数
            call["args"]["subject"] = note
        res = await registry.acall(call["action"], **call["args"])
        state.scratchpad["tool_result"] = res.result
        state.final_output = res.result
        return state

    @app.router("approval_node")
    async def route_approval(state):
        return "tool_node" if state.error is None else "__END__"

    app.set_entry_point("llm_node")
    return app, saver


def make_state(tid):
    return SynapseState(thread_id=tid, messages=[{"role": "user", "content": "帮我发邮件"}])


# ============================================================================


def test_sensitive_tool_pauses_and_persists_to_sqlite():
    app, saver = build_approval_app()
    state = run(app.run(make_state("hitl-1")))

    # 挂起：_interrupt 标记 + 恢复点 + 未完成
    intr = state.scratchpad["_interrupt"]
    assert intr["task"] == "tool_approval"
    assert intr["payload"]["tool_call"]["action"] == "send_email"
    assert state.next_node == "approval_node"  # resume 后重跑该节点
    assert state.final_output is None
    assert state.step_count == 1  # llm 完成，approval 挂起未计步

    # 状态已写入 SQLite checkpoint（按用户要求落盘挂起）
    ck = run(saver.load("hitl-1"))
    assert ck is not None
    assert ck.scratchpad["_interrupt"]["task"] == "tool_approval"


def test_resume_approve_continues_flow():
    app, _ = build_approval_app()
    s1 = run(app.run(make_state("hitl-2")))
    final = run(app.resume(s1, decision="approve"))  # 纯放行，无修正意见

    assert final.final_output["sent"] is True
    assert final.final_output["subject"] == "涨薪申请"  # 未修正则原参数执行
    assert final.scratchpad["approval_note"] is None
    assert "_interrupt" not in final.scratchpad  # 挂起已解除
    assert final.error is None


def test_resume_with_revision_note_overrides_args():
    app, _ = build_approval_app()
    s1 = run(app.run(make_state("hitl-3")))
    final = run(app.resume(s1, decision="approve", note="改主题：涨薪 50%"))

    assert final.final_output["subject"] == "改主题：涨薪 50%"  # 修正意见覆盖参数
    assert final.scratchpad["approval_note"] == "改主题：涨薪 50%"


def test_resume_reject_sets_error():
    app, _ = build_approval_app()
    s1 = run(app.run(make_state("hitl-4")))
    final = run(app.resume(s1, decision="reject", note="不要发"))

    assert final.error is not None
    assert "Human rejected" in final.error
    assert final.final_output is None  # 未执行敏感操作


def test_resume_by_thread_id_from_checkpoint():
    app, _ = build_approval_app()
    run(app.run(make_state("hitl-5")))  # 挂起后不持有 state 对象
    final = run(app.resume("hitl-5", decision="approve"))  # 仅凭 thread_id 恢复

    assert final.final_output["sent"] is True
    assert final.step_count == 3  # llm, approval(挂起重跑), tool（挂起节点不重复计步）


def test_resume_requires_pending_state():
    app, _ = build_approval_app()
    state = SynapseState(thread_id="hitl-6", messages=[])
    with pytest.raises(Exception, match="未挂起"):
        run(app.resume(state, decision="approve"))


def test_interrupt_passes_through_node_retries():
    """InterruptSignal 穿透 max_retries：挂起不触发重试。"""
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("pending", max_retries=3)
    async def pending(state):
        raise InterruptSignal(task="manual_review", payload={"why": "rule"}, thread_id=state.thread_id)

    app.set_entry_point("pending")
    state = run(app.run(SynapseState(thread_id="hitl-7")))
    assert state.scratchpad["_interrupt"]["task"] == "manual_review"
    assert state.step_count == 0  # 未重试、未计步


def test_interrupt_helper_attaches_payload():
    app = SynapseGraph(state_schema=SynapseState)

    @app.node("gate")
    async def gate(state):
        await app.interrupt(state, task="review", payload={"risk": "high"})

    app.set_entry_point("gate")
    state = run(app.run(SynapseState(thread_id="hitl-8")))
    assert state.scratchpad["_interrupt"]["payload"] == {"risk": "high"}


def test_redis_saver_requires_redis_installed():
    try:
        import redis  # noqa: F401
        pytest.skip("redis-py 已安装，跳过缺依赖分支")
    except ImportError:
        from synapse_agent import RedisCheckpointSaver

        with pytest.raises(Exception, match="redis-py"):
            RedisCheckpointSaver()
