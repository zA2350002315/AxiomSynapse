import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app.durable_execution.delivery import ReviewRequest, TaskDelivery
from app.durable_execution.task_manager import TaskManager
from app.durable_execution.workspace import TaskPlan, TaskWorkspace, WorkspaceConflict, initial_workspace
from app.program.lifecycle import file_digest


def setup_delivery(tmp_path):
    plan = TaskPlan.model_validate({"goal": "report", "steps": [
        {"id": "facts", "goal": "collect facts", "outputs": ["facts.md"]},
        {"id": "analysis", "goal": "analyze independently"},
        {"id": "report", "goal": "write report", "depends_on": ["facts", "analysis"]}]})
    path = tmp_path / "facts.md"
    path.write_text("sources", encoding="utf-8")
    manager = TaskManager(str(tmp_path / "tasks.db"))
    task = manager.create_task("report", {}, metadata={"owner_id": "alice", "workspace": initial_workspace(plan, str(tmp_path))})
    workspace = TaskWorkspace(manager)
    for step in plan.steps:
        workspace.update_run(task.task_id, 1, step.id, {"status": "completed", "revision": 1,
            "reply": step.goal, "artifacts": {"facts.md": file_digest(path)} if step.id == "facts" else {}})
    manager._update_task(task.task_id, status="completed")
    return manager, task.task_id, workspace, TaskDelivery(manager), path


def test_feedback_preview_is_targeted_persistent_and_does_not_execute(tmp_path):
    manager, task_id, workspace, delivery, _ = setup_delivery(tmp_path)
    result = delivery.submit(task_id, ReviewRequest(revision=1, status="changes_requested",
        step_id="facts", path="facts.md", note="add source URLs"), "alice", preview=True)
    assert result["reused"] == ["analysis"]
    assert result["invalidated"] == ["facts", "report"]
    assert "add source URLs" in result["plan"]["steps"][0]["instructions"]
    assert result["plan"]["steps"][0]["goal"] == "collect facts"
    assert result["plan"]["goal"] == "report"
    task, state = workspace.get(task_id)
    assert task.status.value == "completed" and state["revision"] == 1
    saved = TaskWorkspace(TaskManager(str(tmp_path / "tasks.db"))).get(task_id)[1]
    assert saved["reviews"][0]["path"] == "facts.md"
    assert len(saved["reviews"][0]["result_digest"]) == 64
    workspace.revise(task_id, TaskPlan.model_validate(result["plan"]), 1, result["review"]["id"])
    state = workspace.get(task_id)[1]
    assert state["reviews"][0]["applied_revision"] == 2
    assert list(state["runs"]) == ["analysis"]


def test_acceptance_is_versioned_and_new_revision_needs_another_review(tmp_path):
    _, task_id, workspace, delivery, _ = setup_delivery(tmp_path)
    delivery.submit(task_id, ReviewRequest(revision=1, status="accepted", note="checked sources"), "alice")
    plan = TaskPlan.model_validate(workspace.get(task_id)[1]["plan"])
    plan.steps[-1].goal = "write a shorter report"
    workspace.revise(task_id, plan, 1)
    state = workspace.get(task_id)[1]
    assert state["revision"] == 2 and state["reviews"][0]["revision"] == 1
    with pytest.raises(WorkspaceConflict, match="版本"):
        delivery.submit(task_id, ReviewRequest(revision=1, status="accepted"), "alice")
    with pytest.raises(WorkspaceConflict, match="尚未"):
        delivery.submit(task_id, ReviewRequest(revision=2, status="accepted"), "alice")


def test_legacy_steps_without_instruction_field_keep_their_reusable_results(tmp_path):
    _, task_id, workspace, _, _ = setup_delivery(tmp_path)
    def strip_default(task, state):
        for step in state["plan"]["steps"]:
            step.pop("instructions", None)
        return None, {}
    workspace.mutate(task_id, strip_default)
    impact = workspace.preview(task_id, TaskPlan.model_validate(workspace.get(task_id)[1]["plan"]))
    assert impact["reused"] == ["facts", "analysis", "report"]
    assert impact["invalidated"] == []


def test_acceptance_rejects_changed_files_and_incomplete_runs(tmp_path):
    manager, task_id, workspace, delivery, path = setup_delivery(tmp_path)
    path.write_text("external change")
    with pytest.raises(WorkspaceConflict, match="发生变化"):
        delivery.submit(task_id, ReviewRequest(revision=1, status="accepted"), "alice")
    workspace.update_run(task_id, 1, "report", {"status": "failed", "revision": 1})
    with pytest.raises(WorkspaceConflict, match="尚未"):
        delivery.submit(task_id, ReviewRequest(revision=1, status="accepted"), "alice")
    assert workspace.get(task_id)[1].get("reviews", []) == []


def test_invalid_feedback_cannot_write_a_review_or_link_to_another_revision(tmp_path):
    manager, task_id, workspace, delivery, _ = setup_delivery(tmp_path)
    for fields in ({"note": " "}, {"note": "fix", "step_id": "missing"},
                   {"note": "fix", "step_id": "facts", "path": "private.txt"}, {"note": "fix"}):
        with pytest.raises(ValueError):
            delivery.submit(task_id, ReviewRequest(revision=1, status="changes_requested", **fields), "alice", preview=True)
    assert workspace.get(task_id)[1].get("reviews", []) == []
    with pytest.raises(ValueError):
        workspace.revise(task_id, TaskPlan.model_validate(workspace.get(task_id)[1]["plan"]), 1, "not-a-review")
    assert workspace.get(task_id)[1]["revision"] == 1
    manager._update_task(task_id, status="running")
    with pytest.raises(WorkspaceConflict):
        delivery.submit(task_id, ReviewRequest(revision=1, status="changes_requested", note="fix"), "alice")


def test_review_and_feedback_endpoints_check_owner_before_mutating(tmp_path, monkeypatch):
    from app import api_durable, durable_execution
    manager, task_id, workspace, _, _ = setup_delivery(tmp_path)
    monkeypatch.setattr(durable_execution, "get_task_manager", lambda: manager)
    def request(body):
        async def receive():
            return {"type": "http.request", "body": json.dumps(body).encode()}
        return Request({"type": "http", "method": "POST", "path": "/", "query_string": b"", "headers": []}, receive)
    async def scenario():
        body = {"revision": 1, "status": "changes_requested", "step_id": "facts", "note": "add citations"}
        for action in ("review", "preview-feedback"):
            denied = await api_durable.durable_task_route(request(body), f"{task_id}/{action}", SimpleNamespace(user_id="bob", user_role="restricted"))
            assert denied.status_code == 403
        assert workspace.get(task_id)[1].get("reviews", []) == []
        allowed = await api_durable.durable_task_route(request(body), f"{task_id}/preview-feedback", SimpleNamespace(user_id="alice", user_role="restricted"))
        assert allowed.status_code == 200
        assert json.loads(allowed.body)["data"]["review"]["reviewer"] == "alice"
        stale = await api_durable.durable_task_route(request({**body, "revision": 9}), f"{task_id}/review", SimpleNamespace(user_id="alice", user_role="restricted"))
        assert stale.status_code == 409
    asyncio.run(scenario())
