import json
from types import SimpleNamespace

import pytest

from app.durable_execution.task_manager import TaskManager
from app.durable_execution.workspace import TaskPlan, TaskWorkspace, WorkspaceConflict, initial_workspace
from app.program.lifecycle import file_digest


def fixture(tmp_path, content=b"hello"):
    path = tmp_path / "report.md"
    path.write_bytes(content)
    plan = TaskPlan.model_validate({"goal":"report", "steps":[{"id":"write","goal":"write","outputs":["report.md"]}]})
    manager = TaskManager(str(tmp_path / "tasks.db"))
    task = manager.create_task("report",{},metadata={"owner_id":"alice","workspace":initial_workspace(plan,str(tmp_path))})
    workspace = TaskWorkspace(manager)
    workspace.update_run(task.task_id,1,"write",{"status":"completed","revision":1,"artifacts":{"report.md":file_digest(path)}})
    return manager, task, workspace, path


def test_preview_returns_recorded_text_but_rejects_changed_or_unrecorded_files(tmp_path):
    manager, task, workspace, path = fixture(tmp_path, "原始报告".encode())
    result = workspace.inspect_artifact(task.task_id,"write","report.md")
    assert result["text"] == "原始报告" and result["kind"] == "text"
    assert result["sha256"] == file_digest(path)
    with pytest.raises(ValueError):
        workspace.inspect_artifact(task.task_id,"write","../outside.md")
    path.write_text("user changes",encoding="utf-8")
    with pytest.raises(WorkspaceConflict):
        workspace.inspect_artifact(task.task_id,"write","report.md")


def test_preview_caps_bytes_without_breaking_multibyte_text(tmp_path):
    content = ("字" * 40000).encode("utf-8")
    _, task, workspace, _ = fixture(tmp_path, content)
    result = workspace.inspect_artifact(task.task_id,"write","report.md")
    assert result["truncated"] and result["size"] == len(content)
    assert result["kind"] == "text" and len(result["text"].encode()) <= 65536


def test_binary_file_never_returns_executable_or_embedded_content(tmp_path):
    _, task, workspace, _ = fixture(tmp_path,b"\x00\x01binary")
    result = workspace.inspect_artifact(task.task_id,"write","report.md")
    assert result["kind"] == "binary" and result["text"] == ""


def test_artifact_endpoint_enforces_task_owner_before_reading_file(tmp_path,monkeypatch):
    import asyncio
    from starlette.requests import Request
    from app import api_durable, durable_execution
    manager,task,_,_=fixture(tmp_path)
    monkeypatch.setattr(durable_execution,"get_task_manager",lambda:manager)
    request=Request({"type":"http","method":"GET","path":"/","query_string":b"step_id=write&path=report.md","headers":[]})
    async def scenario():
        denied=await api_durable.durable_task_route(request,task.task_id+"/artifact",SimpleNamespace(user_role="restricted",user_id="bob"))
        assert denied.status_code == 403
        allowed=await api_durable.durable_task_route(request,task.task_id+"/artifact",SimpleNamespace(user_role="restricted",user_id="alice"))
        assert allowed.status_code == 200 and json.loads(allowed.body)["data"]["text"] == "hello"
    asyncio.run(scenario())
