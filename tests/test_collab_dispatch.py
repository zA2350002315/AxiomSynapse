from app.collaboration_v2.agent import AgentInstance
from app.collaboration_v2.session import CollaborationSession
from app.collaboration_v2.types import CollabMessage, PRESET_ROLES


def message(content, **kwargs):
    return CollabMessage(msg_id="m",session_id="s",sender_id="agent_leader_x",sender_type="agent",content=content,**kwargs)


def test_specialists_do_not_react_to_incidental_role_names_or_report_keywords():
    writer=AgentInstance("writer",PRESET_ROLES["writer"],"s")
    assert writer._should_respond(message("研究员已经确认，写手的报告无需重写")) == 0
    assert writer._should_respond(message("@写手 请根据现有资料成文")) > 0
    assert writer._should_respond(message("请成文",metadata={"mentions":["writer"]})) > 0


def test_leader_reviews_text_but_not_tool_trace():
    leader=AgentInstance("leader",PRESET_ROLES["leader"],"s")
    assert leader._should_respond(message("完成核查，发现一个缺口")) > 0
    assert leader._should_respond(message("search output",msg_type="tool_result")) == 0


def test_session_routes_human_task_through_leader_but_keeps_solo_roles_working():
    session=CollaborationSession(roles=["leader","researcher","writer"])
    request=CollabMessage(msg_id="h",session_id="s",sender_type="human",content="请调研并写报告")
    for agent in session.agents.values():
        assert bool(agent._should_respond(request)) == (agent.role.role_id == "leader")
    solo=CollaborationSession(roles=["researcher"])
    assert next(iter(solo.agents.values()))._should_respond(request) > 0


def test_incidental_name_does_not_force_a_new_assignment():
    writer=AgentInstance("writer",PRESET_ROLES["writer"],"s")
    writer.memory.add_message(message("写手已经完成报告"))
    prompt=writer._build_engine_user_message()
    assert "上面的消息里明确点名/分工给你了" not in prompt
    assert "通常不超过 200 字" in prompt
    assert "必要证据与验收不能省略" in prompt


def test_system_roster_does_not_dispatch_all_members():
    notice = CollabMessage(msg_id="start", session_id="s", sender_type="system",
                           content="用户任务：调研任务。参与成员：Leader, 研究员, 写手")
    for role in ("leader", "researcher", "writer"):
        agent = AgentInstance(role, PRESET_ROLES[role], "s")
        assert agent._should_respond(notice) == 0
    notice.metadata["mentions"] = ["researcher"]
    assert AgentInstance("researcher", PRESET_ROLES["researcher"], "s")._should_respond(notice) > 0
