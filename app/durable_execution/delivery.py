"""Human review and targeted feedback on versioned task results."""
import copy
import hashlib
import json
import time
import uuid

from pydantic import BaseModel, Field
from typing import Literal

from .models import TaskStatus
from .workspace import TaskPlan, TaskWorkspace, WorkspaceConflict


class ReviewRequest(BaseModel):
    revision: int = Field(ge=1)
    status: Literal["accepted", "changes_requested"]
    note: str = Field(default="", max_length=4000)
    step_id: str = ""
    path: str = ""


class TaskDelivery:
    def __init__(self, manager):
        self.workspace = TaskWorkspace(manager)

    def submit(self, task_id, request: ReviewRequest, reviewer, *, preview=False):
        def change(task, workspace):
            if request.revision != workspace["revision"]:
                raise WorkspaceConflict("结果版本已更新，请刷新后重新检查")
            from .steering import pending_intents
            if (preview or request.status == "accepted") and pending_intents(workspace):
                raise WorkspaceConflict("请先处理待调整指令，再修订或确认交付")
            note = request.note.strip()
            if request.status == "changes_requested" and not note:
                raise ValueError("请填写需要修改的内容")
            if preview and request.status != "changes_requested":
                raise ValueError("只有修改意见可以生成修订草案")
            if request.path and not request.step_id:
                raise ValueError("文件反馈需要指定生产步骤")
            run = workspace["runs"].get(request.step_id) if request.step_id else None
            if request.step_id and (not run or run["status"] != "completed"):
                raise ValueError("请选择已有完成结果的步骤")
            if request.path and request.path not in run.get("artifacts", {}):
                raise ValueError("该文件不是所选步骤的交付物")
            if request.status == "accepted":
                if request.step_id or request.path:
                    raise ValueError("确认完成针对整份任务结果")
                if task.status != TaskStatus.COMPLETED or any(
                    workspace["runs"].get(step["id"], {}).get("status") != "completed"
                    for step in workspace["plan"]["steps"]
                ):
                    raise WorkspaceConflict("任务尚未执行完成，不能确认交付")
                if self.workspace.artifact_changes(workspace):
                    raise WorkspaceConflict("已记录的输入或交付物发生变化，请先检查结果")
            record = {"id": uuid.uuid4().hex, "revision": request.revision,
                      "status": request.status, "note": note, "reviewer": reviewer,
                      "step_id": request.step_id, "path": request.path, "created_at": time.time()}
            if run:
                record["result_digest"] = hashlib.sha256(json.dumps(
                    {"reply": run.get("reply", ""), "artifacts": run.get("artifacts", {})},
                    sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            result = {"review": record}
            if preview:
                if not request.step_id:
                    raise ValueError("请选择需要修改的结果")
                plan = TaskPlan.model_validate(copy.deepcopy(workspace["plan"]))
                step = next(step for step in plan.steps if step.id == request.step_id)
                target = f"针对交付文件 {json.dumps(request.path, ensure_ascii=False)}" if request.path else "针对本步交付结果"
                step.instructions += f"\n\n用户修改意见（{target}）：\n{note}\n保留原要求，完成修改并重新检查交付。"
                step.instructions = step.instructions.strip()
                result.update(plan=plan.model_dump(), **self.workspace.impact(workspace, plan), revision=workspace["revision"])
            workspace.setdefault("reviews", []).append(record)
            return result, {}
        return self.workspace.mutate(task_id, change, idle=True)
