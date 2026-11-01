import asyncio
import json
from types import SimpleNamespace

from starlette.requests import Request

from app.durable_execution.executor import TaskExecutor
from app.durable_execution.task_manager import TaskManager
from app.durable_execution.workspace import TaskWorkspace
from synapse_agent import SynapseGraph, SynapseState


def request(body, method="POST"):
    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode()}
    return Request({"type": "http", "method": method, "path": "/", "query_string": b"", "headers": []}, receive)


def test_real_executor_and_graph_checkpoints_execute_revision_without_repeating_parent(tmp_path, monkeypatch):
    from app import bootstrap, durable_execution, integration
    from app.sandbox import _workdir
    monkeypatch.setenv("SA_WORKDIR", str(tmp_path))
    monkeypatch.setattr(bootstrap, "_LOOP", None)
    manager = TaskManager(str(tmp_path / "tasks.db"))
    executor = TaskExecutor(manager)
    monkeypatch.setattr(durable_execution, "get_task_manager", lambda: manager)
    monkeypatch.setattr(durable_execution, "get_task_executor", lambda **kw: executor)
    monkeypatch.setattr(integration, "_integration_state", dict(integration._integration_state))
    calls = []
    graph = SynapseGraph()
    @graph.node("work")
    async def work(state):
        calls.append(state.thread_id)
        state.final_output = state.messages[0]["content"]
        output = _workdir() / ("source.txt" if state.thread_id.endswith("source") else "report.txt")
        output.write_text("revision " + str(len(calls)), encoding="utf-8")
        state.tool_calls_log.append({"ok": True, "outputs": [str(output)]})
        return state
    graph.set_entry_point("work")
    sessions = {}
    async def run(thread_id, query, **kwargs):
        state = await graph.run(SynapseState(thread_id=thread_id, messages=[{"role": "user", "content": query}]))
        sessions[thread_id] = state
        return {"reply": "done"}
    integration.init_durable_execution(lambda: SimpleNamespace(run=run, sessions=sessions))
    plan = {"goal": "report", "acceptance": ["files exist"], "steps": [
        {"id": "source", "goal": "collect source", "outputs": ["source.txt"]},
        {"id": "report", "goal": "write report", "depends_on": ["source"], "outputs": ["report.txt"]}]}
    async def finish():
        await asyncio.gather(*list(executor._running_tasks.values()))
        await asyncio.sleep(0)
    async def scenario():
        task = await executor.submit_task("report", {"workspace_plan": plan})
        await finish()
        result = manager.get_task(task.task_id)
        assert result.status.value == "completed" and result.current_step == 2
        assert manager.get_latest_checkpoint(task.task_id).metadata["workspace_step"] == "report"
        assert set(result.metadata["workspace"]["runs"]["report"]["artifacts"]) == {"report.txt"}
        from app.durable_execution.workspace import TaskPlan
        updated = TaskPlan.model_validate(plan)
        updated.steps[1].goal = "write a shorter report"
        updated.steps[1].instructions = "Feedback: include source URLs."
        change = TaskWorkspace(manager).revise(task.task_id, updated, 1)
        assert change["reused"] == ["source"]
        await executor.resume_task(task.task_id)
        await finish()
        assert len(calls) == 3 and calls[0].endswith("source") and calls[-1].endswith("report")
        assert manager.get_task(task.task_id).metadata["workspace"]["revision"] == 2
        assert "Feedback: include source URLs." in sessions[calls[-1]].messages[0]["content"]
    asyncio.run(scenario())


def test_workspace_api_ownership_revision_conflicts_and_reserved_metadata(tmp_path, monkeypatch):
    from app import api_durable, bootstrap, durable_execution
    from app.durable_execution.workspace import TaskPlan, initial_workspace
    manager = TaskManager(str(tmp_path / "tasks.db"))
    monkeypatch.setattr(durable_execution, "get_task_manager", lambda: manager)
    monkeypatch.setattr(bootstrap, "_LOOP", None)
    plan = TaskPlan.model_validate({"goal": "goal", "steps": [{"id": "a", "goal": "a"}]})
    task = manager.create_task("task", {}, metadata={"owner_id": "alice", "workspace": initial_workspace(plan, str(tmp_path))})
    manager._update_task(task.task_id, status="paused")
    alice = SimpleNamespace(user_role="restricted", user_id="alice")
    bob = SimpleNamespace(user_role="restricted", user_id="bob")
    async def scenario():
        body = {"plan": plan.model_dump(), "revision": 1}
        denied = await api_durable.durable_task_route(request(body), task.task_id + "/revise", bob)
        assert denied.status_code == 403
        preview = await api_durable.durable_task_route(request(body), task.task_id + "/preview-revision", alice)
        assert json.loads(preview.body)["data"]["invalidated"] == ["a"]
        saved = await api_durable.durable_task_route(request(body), task.task_id + "/revise", alice)
        assert saved.status_code == 200
        conflict = await api_durable.durable_task_route(request(body), task.task_id + "/revise", alice)
        assert conflict.status_code == 409
        await api_durable._durable_update(manager, task.task_id, {"metadata": {"workspace": {"revision": 99}, "owner_id": "bob"}})
        assert manager.get_task(task.task_id).metadata["workspace"]["revision"] == 2
        assert manager.get_task(task.task_id).metadata["owner_id"] == "alice"
    asyncio.run(scenario())


def test_checkpoint_keeps_task_step_progress_separate_from_graph_steps(tmp_path):
    manager = TaskManager(str(tmp_path / "tasks.db"))
    task = manager.create_task("task", {})
    manager.update_progress(task.task_id, 1, .5, 2)
    manager.save_checkpoint(task.task_id, "child", 19, "next", {}, metadata={"workspace_step": "a"})
    assert manager.get_task(task.task_id).current_step == 1


def test_task_workdir_is_scoped_to_async_execution_and_threads(tmp_path, monkeypatch):
    from app.sandbox import _TASK_WORKDIR, _workdir
    other = tmp_path / "other"
    monkeypatch.setenv("SA_WORKDIR", str(other))
    async def scenario():
        token = _TASK_WORKDIR.set(tmp_path)
        try:
            assert _workdir() == tmp_path
            assert await asyncio.to_thread(_workdir) == tmp_path
        finally:
            _TASK_WORKDIR.reset(token)
        assert _workdir() == other
    asyncio.run(scenario())


def test_workspace_approval_restores_actual_engine_and_writes_once(tmp_path, monkeypatch):
    from app import bootstrap, durable_execution, integration
    from tests.test_program_lifecycle import build_task_engine, finish
    engine, _, writes, _, output = build_task_engine(tmp_path, monkeypatch)
    engine.hitl_mode = "strict"
    engine._build_graph()
    manager = TaskManager(str(tmp_path / "tasks.db"))
    executor = TaskExecutor(manager)
    monkeypatch.setattr(bootstrap, "_LOOP", None)
    monkeypatch.setattr(durable_execution, "get_task_manager", lambda: manager)
    monkeypatch.setattr(durable_execution, "get_task_executor", lambda **kw: executor)
    monkeypatch.setattr(integration, "_integration_state", dict(integration._integration_state))
    integration.init_durable_execution(lambda: engine)
    async def drain():
        await asyncio.gather(*list(executor._running_tasks.values()))
        await asyncio.sleep(0)
    async def scenario():
        task = await executor.submit_task("report", {"workspace_plan": {"goal": "统计 input.txt 并生成报告", "steps": [
            {"id": "report", "goal": "生成 report.json", "outputs": ["report.json"]}]}})
        assert task.total_steps == 1
        await drain()
        assert manager.get_task(task.task_id).pause_reason == "human_approval"
        assert await executor.resume_task(task.task_id) is None
        for _ in range(4):
            resumed = await executor.resume_task(task.task_id, decision="approve")
            assert resumed is not None
            await drain()
            if manager.get_task(task.task_id).status.value != "paused":
                break
        saved = manager.get_task(task.task_id)
        assert saved.status.value == "completed", saved.error
        assert output.is_file() and len(writes) == 1
        assert "report.json" in saved.metadata["workspace"]["runs"]["report"]["artifacts"]
        await finish(engine)
    asyncio.run(scenario())


def test_restart_after_graph_commit_recovers_step_result_without_repeating_writes(tmp_path, monkeypatch):
    from app import bootstrap, durable_execution, integration
    from tests.test_program_lifecycle import build_task_engine, finish
    from app.durable_execution.workspace import TaskWorkspace
    engine, _, writes, _, _ = build_task_engine(tmp_path, monkeypatch)
    manager = TaskManager(str(tmp_path / "tasks.db"))
    executor = TaskExecutor(manager)
    monkeypatch.setattr(bootstrap, "_LOOP", None)
    monkeypatch.setattr(durable_execution, "get_task_manager", lambda: manager)
    monkeypatch.setattr(durable_execution, "get_task_executor", lambda **kw: executor)
    monkeypatch.setattr(integration, "_integration_state", dict(integration._integration_state))
    integration.init_durable_execution(lambda: engine)
    original = TaskWorkspace.update_run
    def lose_final_commit(self, task_id, revision, step_id, run):
        if run["status"] == "completed":
            raise RuntimeError("process lost before task result commit")
        return original(self, task_id, revision, step_id, run)
    async def drain(instance):
        await asyncio.gather(*list(instance._running_tasks.values()))
        await asyncio.sleep(0)
    async def scenario():
        with monkeypatch.context() as failure:
            failure.setattr(TaskWorkspace, "update_run", lose_final_commit)
            task = await executor.submit_task("report", {"workspace_plan": {"goal": "生成报告", "steps": [
                {"id": "report", "goal": "统计 input.txt 并生成 report.json", "outputs": ["report.json"]}]}})
            await drain(executor)
        assert len(writes) == 1
        assert manager.get_latest_checkpoint(task.task_id).metadata["phase"] == "after_node"
        # A process termination leaves the durable task running, while its graph
        # checkpoint has already committed the tool effects and final result.
        manager._update_task(task.task_id, status="running")
        restarted_manager = TaskManager(str(tmp_path / "tasks.db"))
        restarted = TaskExecutor(restarted_manager)
        monkeypatch.setattr(durable_execution, "get_task_manager", lambda: restarted_manager)
        monkeypatch.setattr(durable_execution, "get_task_executor", lambda **kw: restarted)
        integration.init_durable_execution(lambda: engine)
        assert await restarted.recover_on_startup() == 1
        await drain(restarted)
        result = restarted_manager.get_task(task.task_id)
        assert result.status.value == "completed", result.error
        assert result.error is None
        assert len(writes) == 1
        await finish(engine)
    asyncio.run(scenario())
