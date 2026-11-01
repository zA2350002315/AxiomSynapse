import asyncio
import json

import pytest

from app.durable_execution.experiment import ExperimentSpec, evaluate_experiment
from app.durable_execution.workspace import TaskPlan, TaskWorkspace, initial_workspace
from app.durable_execution.task_manager import TaskManager
from app.program.lifecycle import file_digest


def specification(**change):
    return ExperimentSpec(step_id="probe", hypothesis="reduce cost", scope="one small sample",
        metric="latency_ms", evidence_path="measurement.json", **change)


def plan():
    return TaskPlan(goal="optimize", experiment=specification(), steps=[
        {"id":"probe", "goal":"measure", "outputs":["measurement.json"]},
        {"id":"implement", "goal":"expand", "depends_on":["probe"]}])


@pytest.mark.parametrize("baseline,candidate,direction,status", [
    (100,80,"lower","passed"), (100,97,"lower","not_improved"),
    (100,120,"higher","passed"), (0,1,"higher","inconclusive"),
    (None,80,"lower","inconclusive"), (True,80,"lower","inconclusive"),
    (float("nan"),80,"lower","inconclusive"),
])
def test_decision_comes_from_finite_measurements_not_written_success(tmp_path,baseline,candidate,direction,status):
    path=tmp_path/"measurement.json"
    path.write_text(json.dumps({"metric":"latency_ms","baseline":baseline,"candidate":candidate,
        "method":"same benchmark command, same sample","observation":"recorded output","passed":True}))
    assert evaluate_experiment(specification(direction=direction),path)["status"] == status


def test_invalid_or_unexplained_evidence_is_inconclusive(tmp_path):
    path=tmp_path/"measurement.json"
    for value in ("not JSON", json.dumps({"metric":"other","baseline":100,"candidate":50}),
                  json.dumps({"metric":"latency_ms","baseline":100,"candidate":50})):
        path.write_text(value)
        assert evaluate_experiment(specification(),path)["status"] == "inconclusive"


@pytest.mark.parametrize("candidate,expected",[(80,"completed"),(99,"paused")])
def test_gate_prevents_expansion_and_cached_resume_does_not_repeat_experiment(tmp_path,candidate,expected):
    manager=TaskManager(str(tmp_path/"tasks.db"))
    task=manager.create_task("optimize",{},metadata={"workspace":initial_workspace(plan(),str(tmp_path))})
    workspace=TaskWorkspace(manager)
    calls=[]
    async def execute(step,context,run):
        calls.append(step.id)
        if step.id == "probe":
            path=tmp_path/"measurement.json"
            path.write_text(json.dumps({"metric":"latency_ms","baseline":100,"candidate":candidate,
                "method":"benchmark command","observation":"sample output"}))
            return {"reply":"measurement","artifacts":{"measurement.json":file_digest(path)},
                    "experiment":evaluate_experiment(plan().experiment,path)}
        return {"reply":"implemented"}
    result=asyncio.run(workspace.run(task,execute))
    if expected == "paused":
        assert result["pending"] and result["pause_reason"] == "experiment_gate"
        assert calls == ["probe"]
        result=asyncio.run(TaskWorkspace(TaskManager(str(tmp_path/"tasks.db"))).run(task,execute))
        assert result["pending"] and calls == ["probe"]
    else:
        assert calls == ["probe","implement"] and result["review_required"]
    changed=plan()
    changed.experiment.minimum_improvement=10
    impact=workspace.preview(task.task_id,changed)
    assert impact["invalidated"] == ["probe","implement"]


def test_implementation_cannot_bypass_experiment_dependency():
    original=plan().model_dump()
    original["steps"][1]["depends_on"]=[]
    with pytest.raises(ValueError,match="前置实验"):
        TaskPlan.model_validate(original)


def test_user_can_explicitly_remove_gate_without_repeating_completed_probe(tmp_path):
    manager=TaskManager(str(tmp_path/"tasks.db"))
    task=manager.create_task("optimize",{},metadata={"workspace":initial_workspace(plan(),str(tmp_path))})
    manager._update_task(task.task_id,status="paused")
    workspace=TaskWorkspace(manager)
    workspace.update_run(task.task_id,1,"probe",{"status":"completed","revision":1,"reply":"no gain","experiment":{"status":"not_improved"}})
    revised=plan(); revised.experiment=None
    impact=workspace.revise(task.task_id,revised,1)
    assert impact["reused"] == ["probe"]
    calls=[]
    async def execute(step,context,run):
        calls.append(step.id); return {"reply":"done"}
    asyncio.run(workspace.run(manager.get_task(task.task_id),execute))
    assert calls == ["implement"]


@pytest.mark.parametrize("candidate,status",[(80,"completed"),(99,"paused")])
def test_real_executor_reads_evidence_and_pauses_before_downstream(tmp_path,monkeypatch,candidate,status):
    from types import SimpleNamespace
    from app import bootstrap, durable_execution, integration
    from app.durable_execution.executor import TaskExecutor
    from app.sandbox import _workdir
    from synapse_agent import SynapseGraph, SynapseState
    monkeypatch.setenv("SA_WORKDIR",str(tmp_path))
    monkeypatch.setattr(bootstrap,"_LOOP",None)
    manager=TaskManager(str(tmp_path/"tasks.db")); executor=TaskExecutor(manager)
    monkeypatch.setattr(durable_execution,"get_task_manager",lambda:manager)
    monkeypatch.setattr(durable_execution,"get_task_executor",lambda **kw:executor)
    monkeypatch.setattr(integration,"_integration_state",dict(integration._integration_state))
    sessions={}; calls=[]; graph=SynapseGraph()
    @graph.node("work")
    async def work(state):
        calls.append(state.thread_id)
        if state.thread_id.endswith("probe"):
            assert "同一测量方法" in state.messages[0]["content"]
            path=_workdir()/"measurement.json"
            path.write_text(json.dumps({"metric":"latency_ms","baseline":100,"candidate":candidate,
                "method":"same benchmark command","observation":"command output"}))
            state.tool_calls_log.append({"ok":True,"outputs":[str(path)]})
        state.final_output="done"; return state
    graph.set_entry_point("work")
    async def run(thread_id,query,**kw):
        state=await graph.run(SynapseState(thread_id=thread_id,messages=[{"role":"user","content":query}]))
        sessions[thread_id]=state; return {"reply":state.final_output}
    integration.init_durable_execution(lambda:SimpleNamespace(run=run,sessions=sessions))
    async def scenario():
        task=await executor.submit_task("experiment",{"workspace_plan":plan().model_dump()})
        await asyncio.gather(*list(executor._running_tasks.values()))
        saved=manager.get_task(task.task_id)
        assert saved.status.value == status
        measurement=saved.metadata["workspace"]["runs"]["probe"]["experiment"]
        assert measurement["candidate"] == candidate
        if status == "paused":
            assert saved.pause_reason == "experiment_gate" and len(calls) == 1
        else:
            assert len(calls) == 2 and measurement["status"] == "passed"
    asyncio.run(scenario())
