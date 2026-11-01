"""Versioned task plans on the existing durable task record."""
from __future__ import annotations

import copy
import json
import time
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from .models import TaskStatus
from .experiment import ExperimentSpec
from .steering import ExecutionPolicy, ComparisonSpec, pending_intents
from typing import Literal


class StepSpec(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    goal: str = Field(min_length=1)
    depends_on: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    instructions: str = ""
    mode: Literal["code", "ask", "inspect"] = "code"


class TaskPlan(BaseModel):
    goal: str = Field(min_length=1)
    steps: list[StepSpec] = Field(min_length=1)
    acceptance: list[str] = Field(default_factory=list)
    experiment: ExperimentSpec | None = None
    policy: ExecutionPolicy = Field(default_factory=ExecutionPolicy)
    comparison: ComparisonSpec | None = None

    @model_validator(mode="after")
    def topology(self):
        if any(step.mode in ("ask","inspect") and step.outputs for step in self.steps):
            raise ValueError("纯文字或只读步骤不能声明文件交付")
        remaining = {step.id: set(step.depends_on) for step in self.steps}
        if len(remaining) != len(self.steps):
            raise ValueError("步骤 ID 不能重复")
        for deps in remaining.values():
            if deps - remaining.keys():
                raise ValueError("依赖引用了不存在的步骤")
        done = set()
        while remaining:
            ready = {key for key, deps in remaining.items() if deps <= done}
            if not ready:
                raise ValueError("步骤依赖存在循环")
            done.update(ready)
            for key in ready:
                remaining.pop(key)
        if self.experiment:
            probe = next((step for step in self.steps if step.id == self.experiment.step_id), None)
            if not probe or probe.depends_on or self.experiment.evidence_path not in probe.outputs:
                raise ValueError("实验步骤必须独立开始，并声明测量记录文件")
            descendants = {probe.id}
            while True:
                expanded = descendants | {step.id for step in self.steps if set(step.depends_on) & descendants}
                if expanded == descendants:
                    break
                descendants = expanded
            if len(descendants) != len(self.steps):
                raise ValueError("所有实施步骤必须依赖前置实验")
        if self.comparison:
            indexed = {step.id:step for step in self.steps}
            spec = self.comparison
            if len({item.id for item in spec.dimensions}) != len(spec.dimensions):
                raise ValueError("比较维度 ID 不能重复")
            ids = spec.route_ids + [spec.summary_id]
            if len(set(ids)) != 3 or any(key not in indexed or indexed[key].mode != "ask" for key in ids):
                raise ValueError("候选路线与比较步骤必须是独立的纯文字步骤")
            if not set(spec.route_ids) <= set(indexed[spec.summary_id].depends_on):
                raise ValueError("比较步骤必须汇集两条候选路线")
            if spec.selected is not None and spec.selected not in spec.route_ids:
                raise ValueError("选定路线不存在")
            if spec.implementation_id and (spec.implementation_id not in indexed or spec.selected not in indexed[spec.implementation_id].depends_on):
                raise ValueError("实施步骤必须依赖选定路线")
        return self


def initial_workspace(plan: TaskPlan, workdir: str) -> dict:
    root = Path(workdir).resolve()
    for step in plan.steps:
        for raw in step.outputs:
            if not (root / raw).resolve().is_relative_to(root):
                raise ValueError("产物路径必须位于任务工作目录内")
    return {"revision": 1, "plan": plan.model_dump(), "workdir": str(root),
            "runs": {}, "history": [], "pause_requested": False}


class WorkspaceConflict(ValueError):
    pass


class TaskWorkspace:
    def __init__(self, manager):
        self.tm = manager

    def get(self, task_id):
        task = self.tm.get_task(task_id)
        if task is None:
            raise KeyError(task_id)
        workspace = task.metadata.get("workspace")
        if workspace is None:
            raise ValueError("该任务没有可修订的步骤计划")
        return task, workspace

    def mutate(self, task_id, change, *, idle=False):
        # Read and update metadata in one transaction, including revision checks.
        with self.tm._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            task = self.tm._row_to_task(row)
            if idle and task.status in (TaskStatus.RUNNING, TaskStatus.PENDING):
                raise WorkspaceConflict("请先暂停任务，等待当前步骤结束后再修订")
            workspace = task.metadata.get("workspace")
            if workspace is None:
                raise ValueError("该任务没有步骤计划")
            result, fields = change(task, workspace)
            task.metadata["workspace"] = workspace
            fields.update(metadata=json.dumps(task.metadata, ensure_ascii=False), updated_at=time.time())
            columns = ",".join(f"{key}=?" for key in fields)
            conn.execute(f"UPDATE tasks SET {columns} WHERE task_id=?", [*fields.values(), task_id])
            return result

    def artifact_changes(self, workspace):
        from app.program.lifecycle import file_digest
        changed = set()
        digests = {}
        root = Path(workspace["workdir"]).resolve()
        for step_id, run in workspace["runs"].items():
            if run["status"] != "completed":
                continue
            for raw, expected in {**run.get("inputs", {}), **run.get("artifacts", {})}.items():
                target = (root / raw).resolve()
                try:
                    if target not in digests:
                        digests[target] = file_digest(target) if target.is_relative_to(root) else None
                    actual = digests[target]
                except OSError:
                    actual = None
                    digests[target] = None
                if actual != expected:
                    changed.add(step_id)
        return changed

    def impact(self, workspace, plan: TaskPlan):
        old = {step["id"]: StepSpec.model_validate(step).model_dump() for step in workspace["plan"]["steps"]}
        new = {step.id: step.model_dump() for step in plan.steps}
        changed = {key for key, step in new.items() if old.get(key) != step}
        reasons = {key: "步骤要求、交付物或依赖发生变化" for key in changed}
        file_changes = self.artifact_changes(workspace)
        changed.update(file_changes)
        reasons.update({key: "已记录的输入或产物文件发生变化" for key in file_changes})
        previous_experiment = workspace["plan"].get("experiment")
        if plan.experiment and plan.experiment.model_dump() != previous_experiment:
            changed.add(plan.experiment.step_id)
            reasons[plan.experiment.step_id] = "实验假设、范围或通过门槛发生变化"
        if plan.comparison and (plan.comparison.criteria != (workspace["plan"].get("comparison") or {}).get("criteria") or [item.model_dump() for item in plan.comparison.dimensions] != (workspace["plan"].get("comparison") or {}).get("dimensions",[])):
            affected=plan.comparison.route_ids+[plan.comparison.summary_id]
            changed.update(affected)
            reasons.update({key:"路线比较标准发生变化" for key in affected})
        if plan.goal != workspace["plan"]["goal"] or plan.acceptance != workspace["plan"].get("acceptance", []):
            changed.update(new)
            reasons.update({key: "总目标或验收要求发生变化" for key in new})
        # Include old edges too: removing an edge must invalidate its consumer.
        while True:
            descendants = {key for key in new if set(new[key]["depends_on"]) & changed
                           or set(old.get(key, {}).get("depends_on", [])) & changed}
            if descendants <= changed:
                break
            reasons.update({key: "依赖的上游步骤需要重新执行" for key in descendants - changed})
            changed.update(descendants)
        reused = [key for key in new if key not in changed
                  and workspace["runs"].get(key, {}).get("status") == "completed"]
        return {"invalidated": [key for key in new if key not in reused],
                "reused": reused, "removed": [key for key in old if key not in new],
                "reasons": {key: reasons.get(key, "尚无可复用的完成结果") for key in new if key not in reused}}

    def inspect_artifact(self, task_id, step_id, path, allow_inputs=False):
        """Read a bounded preview only from the current task's recorded outputs."""
        import hashlib
        _, workspace = self.get(task_id)
        run = workspace["runs"].get(step_id)
        records = run.get("inputs" if allow_inputs else "artifacts",{}) if run else {}
        if not run or run["status"] != "completed" or path not in records:
            raise ValueError("该文件不是此步骤已记录的文件")
        root = Path(workspace["workdir"]).resolve()
        target = (root / path).resolve()
        if not target.is_relative_to(root):
            raise ValueError("交付物已不在任务工作目录内")
        digest, preview, size = hashlib.sha256(), bytearray(), 0
        with target.open("rb") as stream:
            while block := stream.read(256 * 1024):
                digest.update(block)
                size += len(block)
                if len(preview) < 65536:
                    preview.extend(block[:65536 - len(preview)])
        if digest.hexdigest() != records[path]:
            raise WorkspaceConflict("交付物已变化，当前内容与该步骤记录不一致；请检查影响范围后再继续")
        try:
            # The prefix can end inside a multibyte character; an incremental
            # decoder keeps complete text while still detecting binary content.
            import codecs
            text = codecs.getincrementaldecoder("utf-8-sig")().decode(bytes(preview), final=size <= 65536)
            kind = "binary" if "\x00" in text else "text"
        except UnicodeDecodeError:
            kind, text = "binary", ""
        return {"path": path, "step_id": step_id, "revision": workspace["revision"],
                "source_revision": run["revision"], "size": size, "sha256": digest.hexdigest(),
                "kind": kind, "text": text if kind == "text" else "", "truncated": size > 65536}

    def preview(self, task_id, plan):
        _, workspace = self.get(task_id)
        initial_workspace(plan, workspace["workdir"])
        return {"revision": workspace["revision"], **self.impact(workspace, plan)}

    def revise(self, task_id, plan, expected_revision, feedback_id=None, intent_ids=None):
        def change(task, workspace):
            if workspace["revision"] != expected_revision:
                raise WorkspaceConflict("任务已被修改，请刷新后再试")
            initial_workspace(plan, workspace["workdir"])
            pending = pending_intents(workspace)
            if {item["id"] for item in pending} != set(intent_ids or []):
                raise WorkspaceConflict("待处理指令已变化，请重新预览调整")
            for item in pending:
                item.update(status="applied", applied_revision=expected_revision+1)
            if feedback_id:
                feedback = next((item for item in workspace.get("reviews", []) if item["id"] == feedback_id), None)
                if not feedback or feedback["revision"] != expected_revision or feedback["status"] != "changes_requested":
                    raise ValueError("修改意见不属于当前版本")
                feedback["applied_revision"] = expected_revision + 1
            impact = self.impact(workspace, plan)
            history = {"revision": workspace["revision"], "plan": copy.deepcopy(workspace["plan"]),
                       "runs": copy.deepcopy(workspace["runs"]), "changed_at": time.time()}
            workspace["history"].append(history)
            workspace["revision"] += 1
            workspace["plan"] = plan.model_dump()
            workspace["runs"] = {key: workspace["runs"][key] for key in impact["reused"]}
            workspace["pause_requested"] = False
            workspace["manual_pause_requested"] = False
            workspace["elapsed_seconds"] = 0
            workspace["live_elapsed_seconds"] = 0
            return {"revision": workspace["revision"], **impact}, {
                "name": plan.goal[:60],
                "status": TaskStatus.PAUSED.value, "pause_reason": "plan_revised", "error": None,
                "output": None, "completed_at": None, "last_checkpoint_id": None,
                "current_step": len(impact["reused"]), "total_steps": len(plan.steps),
                "progress": len(impact["reused"]) / len(plan.steps)}
        return self.mutate(task_id, change, idle=True)

    def pause(self, task_id):
        def change(task, workspace):
            if task.status != TaskStatus.RUNNING:
                raise WorkspaceConflict("只有执行中的任务可以请求暂停")
            workspace["pause_requested"] = True
            workspace["manual_pause_requested"] = True
            return None, {}
        self.mutate(task_id, change)

    def update_run(self, task_id, revision, step_id, run):
        def change(task, workspace):
            if workspace["revision"] != revision:
                raise WorkspaceConflict("任务版本已变化")
            workspace["runs"][step_id] = run
            completed = sum(item["status"] == "completed" for item in workspace["runs"].values())
            total = len(workspace["plan"]["steps"])
            return None, {"current_step": completed, "total_steps": total, "progress": completed / total}
        self.mutate(task_id, change)

    def claim_run(self, task_id, revision, step_id, run):
        def change(task, workspace):
            if workspace["revision"] != revision:
                raise WorkspaceConflict("任务版本已变化")
            reason = "intent_change" if pending_intents(workspace) else "user_pause" if workspace["pause_requested"] else None
            if reason:
                return reason, {}
            workspace["runs"][step_id] = run
            return None, {}
        return self.mutate(task_id, change)

    def charge_elapsed(self, task_id, revision, seconds):
        def change(task, workspace):
            if workspace["revision"] == revision:
                workspace["elapsed_seconds"] = workspace.get("elapsed_seconds",0) + seconds
                workspace["live_elapsed_seconds"] = workspace["elapsed_seconds"]
            return None, {}
        self.mutate(task_id, change)

    def update_budget(self,task_id,revision,limits,author,intent_ids=None):
        from .steering import ExecutionPolicy
        keys = {"boundary_budget_s","max_graph_nodes","max_tool_requests","max_total_tokens"}
        if not isinstance(limits,dict) or not limits or set(limits)-keys:
            raise ValueError("请提供有效的时间、节点、工具或 token 预算")
        def change(task,workspace):
            if workspace["revision"] != revision:
                raise WorkspaceConflict("任务版本已变化，请刷新预算")
            if task.status != TaskStatus.PAUSED:
                raise WorkspaceConflict("请先等待任务暂停，再调整执行预算")
            intents = pending_intents(workspace)
            if {item["id"] for item in intents} != set(intent_ids or []):
                raise WorkspaceConflict("请先处理其他待调整指令")
            previous = dict(workspace["plan"].get("policy",{}))
            policy = ExecutionPolicy.model_validate({**previous,**limits})
            workspace["plan"]["policy"] = policy.model_dump()
            for item in intents:
                item.update(status="applied",applied_revision=revision,control_action="budget")
            workspace.setdefault("budget_history",[]).append({"revision":revision,"before":previous,"after":policy.model_dump(),"author":author,"at":time.time()})
            workspace["pause_requested"] = False
            workspace["manual_pause_requested"] = False
            return {"policy":policy.model_dump()},{}
        return self.mutate(task_id,change,idle=True)

    async def run(self, task, execute):
        import asyncio
        _, state = await asyncio.to_thread(self.get,task.task_id)
        revision, started = state["revision"], time.monotonic()
        try:
            return await self._run(task,execute,started)
        finally:
            try:
                await asyncio.shield(asyncio.to_thread(self.charge_elapsed,task.task_id,revision,time.monotonic()-started))
            except KeyError:
                pass  # A cancelled task can have been explicitly deleted.

    async def _run(self, task, execute, started):
        import asyncio
        _, workspace = await asyncio.to_thread(self.get, task.task_id)
        plan = TaskPlan.model_validate(workspace["plan"])
        revision = workspace["revision"]
        if await asyncio.to_thread(self.artifact_changes, workspace):
            return {"error": "已有步骤的输入或产物已变化，请预览并修订计划后继续，避免复用过时结果。"}

        async def one(step, snapshot):
            previous = snapshot["runs"].get(step.id,{})
            run = {**previous, "status":"running", "revision":revision,
                   "thread_id":previous.get("thread_id") or f"{task.task_id}-r{revision}-{step.id}",
                   "started_at":previous.get("started_at",time.time())}
            boundary = await asyncio.to_thread(self.claim_run,task.task_id,revision,step.id,run)
            if boundary:
                return {"pending":True,"pause_reason":boundary}
            context = {key:snapshot["runs"][key].get("reply","") for key in step.depends_on}
            try:
                result = await execute(step,context,run)
                for key in ("resources","artifacts","inputs","reply"):
                    if result.get(key) is not None:
                        run[key] = result[key]
                if result.get("assessment") is not None:
                    run["assessment"]=result["assessment"]
                if result.get("pending"):
                    run.update(status="paused",pending=result)
                    await asyncio.to_thread(self.update_run,task.task_id,revision,step.id,run)
                    return {**result,"pause_reason":result.get("pause_reason","human_approval"),"step_id":step.id}
                if result.get("error") or result.get("truncated"):
                    raise ValueError(result.get("error") or "当前步骤未完整执行")
                if not str(result.get("reply") or "").strip() and not result.get("artifacts"):
                    raise ValueError("当前步骤没有可交付的回复或产物")
                run.update(status="completed",reply=result.get("reply",""),artifacts=result.get("artifacts",{}),
                           inputs=result.get("inputs",{}),completed_at=time.time())
                if result.get("experiment") is not None:
                    run["experiment"] = result["experiment"]
                run.pop("error",None); run.pop("pending",None)
            except asyncio.CancelledError:
                run["status"] = "interrupted"
                await asyncio.shield(asyncio.to_thread(self.update_run,task.task_id,revision,step.id,run))
                raise
            except Exception as exc:
                run.update(status="failed",error=str(exc))
                await asyncio.to_thread(self.update_run,task.task_id,revision,step.id,run)
                return {"error":str(exc),"step_id":step.id}
            await asyncio.to_thread(self.update_run,task.task_id,revision,step.id,run)
            return {}

        while True:
            _, workspace = await asyncio.to_thread(self.get, task.task_id)
            completed = {key for key,run in workspace["runs"].items() if run["status"] == "completed"}
            if pending_intents(workspace):
                return {"pending":True,"pause_reason":"intent_change"}
            if plan.experiment and plan.experiment.step_id in completed:
                measurement = workspace["runs"][plan.experiment.step_id].get("experiment",{})
                if measurement.get("status") != "passed":
                    return {"pending":True,"pause_reason":"experiment_gate","experiment":measurement}
            remaining = [step for step in plan.steps if step.id not in completed]
            if not remaining:
                break
            if workspace["pause_requested"]:
                return {"pending":True,"pause_reason":"user_pause"}
            if plan.policy.boundary_budget_s and workspace.get("elapsed_seconds",0)+time.monotonic()-started >= plan.policy.boundary_budget_s:
                return {"pending":True,"pause_reason":"budget_limit"}
            ready = [step for step in remaining if set(step.depends_on) <= completed]
            routes = [step for step in ready if plan.comparison and step.id in plan.comparison.route_ids and step.mode == "ask"]
            group = routes if plan.comparison and plan.comparison.parallel and len(routes) == 2 else ready[:1]
            results = await asyncio.gather(*(one(step,workspace) for step in group),return_exceptions=True)
            for result in results:
                if isinstance(result,BaseException):
                    raise result
            for key in ("pending","error"):
                stopped = next((result for result in results if result.get(key)),None)
                if stopped:
                    return stopped
        return {"reply":"\n\n".join(f"### {step.goal}\n{workspace['runs'][step.id].get('reply','')}" for step in plan.steps),
                "revision":revision,"review_required":True,
                "artifacts":{path:digest for run in workspace["runs"].values() for path,digest in run.get("artifacts",{}).items()}}
