import asyncio

import pytest

from app.durable_execution.models import TaskStatus
from app.durable_execution.task_manager import TaskManager
from app.durable_execution.workspace import TaskPlan, TaskWorkspace, WorkspaceConflict, initial_workspace
from app.program.lifecycle import file_digest


def plan():
    return TaskPlan.model_validate({"goal": "prepare a report", "steps": [
        {"id": "facts", "goal": "collect facts", "outputs": ["facts.txt"]},
        {"id": "analysis", "goal": "analyze"},
        {"id": "report", "goal": "write report", "depends_on": ["facts", "analysis"]}]})


def task_workspace(tmp_path, status=TaskStatus.PENDING):
    tm = TaskManager(str(tmp_path / "tasks.db"))
    task = tm.create_task("report", {}, metadata={"owner_id": "alice", "workspace": initial_workspace(plan(), str(tmp_path))})
    tm._update_task(task.task_id, status=status.value)
    return tm, task, TaskWorkspace(tm)


@pytest.mark.parametrize("steps", [
    [{"id": "a", "goal": "a", "depends_on": ["missing"]}],
    [{"id": "a", "goal": "a", "depends_on": ["b"]}, {"id": "b", "goal": "b", "depends_on": ["a"]}],
    [{"id": "a", "goal": "a"}, {"id": "a", "goal": "b"}],
])
def test_plan_rejects_invalid_dependencies(steps):
    with pytest.raises(ValueError):
        TaskPlan.model_validate({"goal": "task", "steps": steps})


def test_incremental_revision_survives_restart_and_reuses_only_unaffected_steps(tmp_path):
    tm, task, workspace = task_workspace(tmp_path)
    calls = []
    async def execute(step, context, run):
        calls.append(step.id)
        if step.id == "report":
            assert set(context) == {"facts", "analysis"}
        artifacts = {}
        if step.id == "facts":
            (tmp_path / "facts.txt").write_text("source", encoding="utf-8")
            artifacts = {"facts.txt": file_digest(tmp_path / "facts.txt")}
        return {"reply": step.goal, "artifacts": artifacts}
    first = asyncio.run(workspace.run(task, execute))
    assert first["review_required"] is True and calls == ["facts", "analysis", "report"]
    tm._update_task(task.task_id, status="completed")
    revised = plan()
    revised.steps[1].goal = "compare two approaches"
    impact = workspace.preview(task.task_id, revised)
    assert impact["revision"] == 1 and impact["reused"] == ["facts"]
    assert impact["invalidated"] == ["analysis", "report"] and impact["removed"] == []
    assert "上游" in impact["reasons"]["report"]
    workspace.revise(task.task_id, revised, 1)
    restarted = TaskManager(str(tmp_path / "tasks.db"))
    saved, state = TaskWorkspace(restarted).get(task.task_id)
    assert state["history"][0]["runs"]["report"]["reply"] == "write report"
    assert saved.status == TaskStatus.PAUSED
    asyncio.run(TaskWorkspace(restarted).run(saved, execute))
    assert calls == ["facts", "analysis", "report", "analysis", "report"]
    assert TaskWorkspace(restarted).get(task.task_id)[1]["runs"]["facts"]["revision"] == 1


def test_changed_artifact_invalidates_producer_and_consumers(tmp_path):
    tm, task, workspace = task_workspace(tmp_path, TaskStatus.COMPLETED)
    (tmp_path / "facts.txt").write_text("original")
    workspace.update_run(task.task_id, 1, "facts", {"status": "completed", "artifacts": {"facts.txt": file_digest(tmp_path / "facts.txt")}})
    workspace.update_run(task.task_id, 1, "analysis", {"status": "completed"})
    workspace.update_run(task.task_id, 1, "report", {"status": "completed"})
    (tmp_path / "facts.txt").write_text("changed")
    assert workspace.preview(task.task_id, plan())["invalidated"] == ["facts", "report"]


def test_running_and_stale_revisions_cannot_overwrite_progress(tmp_path):
    tm, task, workspace = task_workspace(tmp_path, TaskStatus.RUNNING)
    with pytest.raises(WorkspaceConflict):
        workspace.revise(task.task_id, plan(), 1)
    tm._update_task(task.task_id, status="paused")
    workspace.revise(task.task_id, plan(), 1)
    with pytest.raises(WorkspaceConflict):
        workspace.revise(task.task_id, plan(), 1)
    assert workspace.get(task.task_id)[1]["revision"] == 2


def test_pause_waits_for_step_boundary_and_retains_completed_result(tmp_path):
    tm, task, workspace = task_workspace(tmp_path, TaskStatus.RUNNING)
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def execute(step, context, run):
            calls.append(step.id)
            entered.set()
            await release.wait()
            return {"reply": "done"}
        running = asyncio.create_task(workspace.run(task, execute))
        await entered.wait()
        await asyncio.to_thread(workspace.pause, task.task_id)
        assert not running.done()
        release.set()
        result = await running
        assert result == {"pending": True, "pause_reason": "user_pause"}
        assert calls == ["facts"]
        assert workspace.get(task.task_id)[1]["runs"]["facts"]["status"] == "completed"
    asyncio.run(scenario())


def test_artifact_paths_cannot_escape_workspace(tmp_path):
    unsafe = plan()
    unsafe.steps[0].outputs = ["../outside.txt"]
    with pytest.raises(ValueError, match="工作目录"):
        initial_workspace(unsafe, str(tmp_path))
