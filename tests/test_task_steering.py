import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app.durable_execution.steering import PlanRequest, TaskSteering, IntentRequest, build_plan, adopt_route, budget_seconds
from app.durable_execution.workspace import TaskPlan, TaskWorkspace, WorkspaceConflict, initial_workspace
from app.durable_execution.task_manager import TaskManager
from app.durable_execution.executor import TaskExecutor


def fixture(tmp_path, plan=None):
    plan = plan or build_plan(PlanRequest(goal="修复一个问题", depth="balanced"))
    manager=TaskManager(str(tmp_path/"tasks.db"))
    task=manager.create_task("task",{},metadata={"owner_id":"alice","workspace":initial_workspace(plan,str(tmp_path))})
    manager._update_task(task.task_id,status="running")
    return manager,task,TaskWorkspace(manager),TaskSteering(manager)


@pytest.mark.parametrize("goal,depth,count",[("解释缓存是什么","direct",1),("修复页面错误","balanced",3),("跨模块重构数据流","thorough",4)])
def test_depth_rules_are_explainable_and_change_actual_plan(goal,depth,count):
    plan=build_plan(PlanRequest(goal=goal))
    assert plan.policy.selected == depth and len(plan.steps) == count and plan.policy.reason
    direct=build_plan(PlanRequest(goal=goal,depth="direct"))
    assert len(direct.steps) == 1
    manual=build_plan(PlanRequest(goal=goal,steps=["only my step"]))
    assert [step.goal for step in manual.steps] == ["only my step"]


def test_running_intent_stops_at_boundary_and_preserves_completed_results(tmp_path):
    manager,task,workspace,steering=fixture(tmp_path)
    calls=[]
    async def execute(step,context,run):
        calls.append(step.id)
        if len(calls) == 1:
            steering.request(task.task_id,IntentRequest(revision=1,note="先别实现，只给方案，预算控制在十分钟内"),"alice")
        return {"reply":"saved result"}
    result=asyncio.run(workspace.run(task,execute))
    assert result["pause_reason"] == "intent_change" and len(calls) == 1
    manager._update_task(task.task_id,status="paused",pause_reason="intent_change")
    assert asyncio.run(TaskExecutor(manager).resume_task(task.task_id)) is None
    draft=steering.preview(task.task_id)
    plan=TaskPlan.model_validate(draft["plan"])
    assert plan.steps[0].id == calls[0] and len(plan.steps) == 2
    assert plan.steps[-1].mode == "ask" and plan.steps[-1].outputs == []
    assert plan.policy.boundary_budget_s == 600
    impact=workspace.revise(task.task_id,plan,1,intent_ids=draft["intent_ids"])
    assert impact["reused"] == calls
    restored=TaskWorkspace(TaskManager(str(tmp_path/"tasks.db"))).get(task.task_id)[1]
    assert restored["intents"][0]["applied_revision"] == 2
    assert restored["intents"][0]["status"] == "applied"


def test_claim_is_atomic_against_an_intent_arriving_after_snapshot(tmp_path,monkeypatch):
    manager,task,workspace,steering=fixture(tmp_path)
    claim=workspace.claim_run
    def race(*args):
        steering.request(task.task_id,IntentRequest(revision=1,note="先别实现，只给方案"),"alice")
        return claim(*args)
    monkeypatch.setattr(workspace,"claim_run",race)
    async def forbidden(*args):
        pytest.fail("a new step started after the intent committed")
    result=asyncio.run(workspace.run(task,forbidden))
    assert result["pause_reason"] == "intent_change"
    assert workspace.get(task.task_id)[1]["runs"] == {}


def test_new_intent_invalidates_old_preview_without_losing_either_instruction(tmp_path):
    manager,task,workspace,steering=fixture(tmp_path)
    manager._update_task(task.task_id,status="paused")
    steering.request(task.task_id,IntentRequest(revision=1,note="补充信息来源"),"alice")
    draft=steering.preview(task.task_id)
    steering.request(task.task_id,IntentRequest(revision=1,note="注明未验证项"),"alice")
    with pytest.raises(WorkspaceConflict):
        workspace.revise(task.task_id,TaskPlan.model_validate(draft["plan"]),1,intent_ids=draft["intent_ids"])
    combined=steering.preview(task.task_id)
    assert len(combined["intent_ids"]) == 2
    assert all("补充信息来源" in step["instructions"] and "注明未验证项" in step["instructions"] for step in combined["plan"]["steps"])
    steering.dismiss(task.task_id,1)
    saved,state=workspace.get(task.task_id)
    assert saved.status.value == "paused" and all(item["status"] == "dismissed" for item in state["intents"])


def test_boundary_budget_pauses_without_starting_another_step(tmp_path):
    plan=build_plan(PlanRequest(goal="task")); plan.policy.boundary_budget_s=10
    _,task,workspace,_=fixture(tmp_path,plan)
    workspace.charge_elapsed(task.task_id,1,10)
    async def forbidden(*args):
        pytest.fail("budget was exhausted before starting the step")
    result=asyncio.run(workspace.run(task,forbidden))
    assert result["pause_reason"] == "budget_limit"
    assert budget_seconds("预算控制在十分钟内") == 600
    assert budget_seconds("分析10分钟的视频") is None
    with pytest.raises(ValueError):
        budget_seconds("限时0秒")


def test_comparison_is_proposal_only_until_user_selects_an_implementation(tmp_path):
    plan=build_plan(PlanRequest(goal="优化项目",route_a="small change",route_b="new architecture"))
    assert plan.steps[0].mode == "inspect"
    assert all(step.mode == "ask" and not step.outputs for step in plan.steps[1:])
    manager,task,workspace,steering=fixture(tmp_path,plan)
    async def execute(step,context,run):
        return {"reply":"proposal: "+step.id}
    asyncio.run(workspace.run(task,execute))
    manager._update_task(task.task_id,status="completed")
    chosen=adopt_route(plan,"route-a")
    impact=workspace.preview(task.task_id,chosen)
    assert impact["reused"] == [step.id for step in plan.steps]
    assert len(impact["invalidated"]) == 1
    assert chosen.steps[-1].mode == "code" and "route-a" in chosen.steps[-1].depends_on
    workspace.revise(task.task_id,chosen,1)
    steering.request(task.task_id,IntentRequest(revision=2,note="保留当前结果，换另一条路线试试"),"alice")
    switched=steering.preview(task.task_id)
    assert switched["plan"]["comparison"]["selected"] == "route-b"
    assert "route-b" in switched["plan"]["steps"][-1]["depends_on"]
    invalid=chosen.model_dump(); invalid["steps"][1]["mode"]="code"
    with pytest.raises(ValueError):
        TaskPlan.model_validate(invalid)


def test_ask_mode_rejects_even_an_unsolicited_tool_call():
    from app.graph_runtime.nodes.tools import _exec_one
    from app.state_schema import sp
    from synapse_agent import SynapseState
    state=SynapseState(thread_id="proposal")
    sp.set(state,"_chat_only",True)
    result=asyncio.run(_exec_one(state,{"action":"write_file","id":"bad","args":{"path":"x","content":"oops"}},None,{}))
    assert result.tool_calls_log == []
    assert "不执行工具" in result.messages[-1]["content"]


def test_speed_request_does_not_implicitly_reenable_implementation(tmp_path):
    manager,task,workspace,steering=fixture(tmp_path)
    manager._update_task(task.task_id,status="paused")
    steering.request(task.task_id,IntentRequest(revision=1,note="先别实现，只给方案"),"alice")
    steering.request(task.task_id,IntentRequest(revision=1,note="快一点"),"alice")
    draft=steering.preview(task.task_id)
    revised=TaskPlan.model_validate(draft["plan"])
    assert revised.policy.delivery_mode == "plan_only"
    assert all(step.mode == "ask" for step in revised.steps)
    workspace.revise(task.task_id,revised,1,intent_ids=draft["intent_ids"])
    steering.request(task.task_id,IntentRequest(revision=2,note="再简化一点，快一点"),"alice")
    assert all(step["mode"] == "ask" for step in steering.preview(task.task_id)["plan"]["steps"])
    initial=build_plan(PlanRequest(goal="先别实现，只给方案"))
    assert initial.steps[0].mode == "ask"
    assert build_plan(PlanRequest(goal="不要只给方案，直接实现功能")).steps[-1].mode == "code"


def test_withdrawing_intent_keeps_an_independent_pause_request(tmp_path):
    manager,task,workspace,steering=fixture(tmp_path)
    workspace.pause(task.task_id)
    steering.request(task.task_id,IntentRequest(revision=1,note="补充来源"),"alice")
    steering.dismiss(task.task_id,1)
    assert workspace.get(task.task_id)[1]["pause_requested"] is True


def test_resume_transaction_cannot_overwrite_a_concurrent_new_intent(tmp_path,monkeypatch):
    manager,task,workspace,steering=fixture(tmp_path)
    manager._update_task(task.task_id,status="paused")
    mutate=TaskWorkspace.mutate
    injected=False
    def race(self,task_id,change,**kw):
        nonlocal injected
        if not injected:
            injected=True
            steering.request(task_id,IntentRequest(revision=1,note="先别实现，只给方案"),"alice")
        return mutate(self,task_id,change,**kw)
    monkeypatch.setattr(TaskWorkspace,"mutate",race)
    assert asyncio.run(TaskExecutor(manager).resume_task(task.task_id)) is None
    assert workspace.get(task.task_id)[1]["intents"][0]["status"] == "pending"


def request(body):
    async def receive():
        return {"type":"http.request","body":json.dumps(body).encode()}
    return Request({"type":"http","method":"POST","path":"/","query_string":b"","headers":[]},receive)


def test_intent_and_route_api_keep_owner_and_version_checks(tmp_path,monkeypatch):
    from app import api_durable,durable_execution
    manager,task,workspace,_=fixture(tmp_path)
    monkeypatch.setattr(durable_execution,"get_task_manager",lambda:manager)
    alice=SimpleNamespace(user_role="restricted",user_id="alice")
    bob=SimpleNamespace(user_role="restricted",user_id="bob")
    async def scenario():
        for action in ("intent","preview-intents","dismiss-intents","preview-route"):
            denied=await api_durable.durable_task_route(request({"revision":1,"note":"只给方案"}),task.task_id+"/"+action,bob)
            assert denied.status_code == 403
        stale=await api_durable.durable_task_route(request({"revision":9,"note":"只给方案"}),task.task_id+"/intent",alice)
        assert stale.status_code == 409
        accepted=await api_durable.durable_task_route(request({"revision":1,"note":"只给方案"}),task.task_id+"/intent",alice)
        assert accepted.status_code == 200
        blocked=await api_durable.durable_task_route(request({}),task.task_id+"/preview-intents",alice)
        assert blocked.status_code == 409
        preview=await api_durable.durable_preview_plan(request({"goal":"解释缓存"}),alice)
        assert preview.status_code == 200
        assert json.loads(preview.body)["data"]["plan"]["policy"]["selected"] == "direct"
    asyncio.run(scenario())
