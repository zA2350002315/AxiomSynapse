"""Explainable task planning, boundary steering and proposal comparisons."""
import copy
import re
import time
import uuid
from typing import Literal

from pydantic import BaseModel, Field, field_validator
from .assessment import Dimension


class ExecutionPolicy(BaseModel):
    requested: Literal["auto", "direct", "balanced", "thorough"] = "auto"
    selected: Literal["direct", "balanced", "thorough"] = "direct"
    reason: str = "沿用原有执行计划"
    boundary_budget_s: int | None = Field(default=None, ge=1, le=86400)
    delivery_mode: Literal["code", "plan_only"] = "code"
    max_graph_nodes: int | None = Field(default=None,ge=1,le=10000)
    max_tool_requests: int | None = Field(default=None,ge=1,le=1000)
    max_total_tokens: int | None = Field(default=None,ge=100,le=2000000)
    interpretation_source: str = "rules"
    planning_usage: dict = Field(default_factory=dict)


class ComparisonSpec(BaseModel):
    route_ids: list[str] = Field(min_length=2, max_length=2)
    summary_id: str
    criteria: str = Field(min_length=1)
    selected: str | None = None
    implementation_id: str | None = None
    parallel: bool = True
    dimensions: list[Dimension] = Field(default_factory=list,max_length=8)


class PlanRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=12000)
    steps: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    depth: Literal["auto", "direct", "balanced", "thorough"] = "auto"
    route_a: str = ""
    route_b: str = ""
    criteria: str = "收益、实施成本、风险与尚未验证的假设"
    smart: bool = True
    budget: dict[str,int | None] = Field(default_factory=dict)
    dimensions: list[Dimension] = Field(default_factory=list,max_length=8)


class IntentRequest(BaseModel):
    revision: int = Field(ge=1)
    note: str = Field(min_length=1, max_length=4000)

    @field_validator("note")
    @classmethod
    def meaningful(cls, value):
        if not value.strip():
            raise ValueError("请填写新的要求")
        return value.strip()


def choose_depth(requested, goal, manual=False, comparison=False):
    if comparison:
        return "thorough", "已要求两条候选路线，采用独立评估与汇总步骤"
    if manual:
        return "balanced", "采用你填写的步骤，不额外拆分"
    if requested != "auto":
        return requested, "采用你手动选择的执行深度"
    if re.search(r"跨模块|重构|迁移|架构|端到端|全盘|多系统|全面|migrat|refactor|architect", goal, re.I):
        return "thorough", "请求包含跨范围调整，安排现状、方案、实施和验证"
    if re.search(r"实现|修复|开发|优化|构建|部署|调试|fix|implement|build|debug|optimi", goal, re.I):
        return "balanced", "请求涉及实际改动，保留目标确认和结果验证"
    return "direct", "未发现复杂改动信号，先用单步处理，减少额外规划"


def depth_steps(goal, depth, prefix="step"):
    stages = [(goal, "code", "直接完成当前目标；避免重复列计划，说明结果和验证范围。")]
    if depth == "balanced":
        stages = [("明确目标与约束", "ask", "仅依据用户描述和已有上下文整理约束，简洁列出未确认项。"),
                  (goal, "code", "执行目标，复用上游结论，不重复规划。"),
                  ("验证结果并交付", "code", "检查实际产物与关键行为，报告未完成或未验证项。")]
    if depth == "thorough":
        stages = [("梳理现状与约束", "inspect", "读取当前项目及约束，本步只调查，不实施改动。"),
                  ("明确方案与取舍", "ask", "根据现状形成简明方案，区分证据、估计与未验证假设。"),
                  (goal, "code", "按方案完成目标，避免重复调查。"),
                  ("验证结果并交付", "code", "验证关键路径与产物，明确实际验证结果及局限。")]
    return [{"id":f"{prefix}-{index+1}", "goal":text, "mode":mode, "instructions":instruction,
             "depends_on":[f"{prefix}-{index}"] if index else [], "outputs":[]} for index,(text,mode,instruction) in enumerate(stages)]


def build_plan(request: PlanRequest):
    from .workspace import TaskPlan
    goal = request.goal.strip()
    if not goal:
        raise ValueError("请填写目标")
    manual = [text.strip() for text in request.steps if text.strip()]
    comparison = bool(request.route_a.strip() or request.route_b.strip())
    if comparison and (not request.route_a.strip() or not request.route_b.strip()):
        raise ValueError("请填写两条候选路线")
    if comparison and manual:
        raise ValueError("候选路线与手动步骤请分别使用")
    selected, reason = choose_depth(request.depth, goal, bool(manual), comparison)
    if manual:
        steps = [{"id":f"step-{i+1}", "goal":text, "depends_on":[f"step-{i}"] if i else []} for i,text in enumerate(manual)]
    else:
        steps = depth_steps(goal, selected)
    spec = None
    if comparison:
        criteria = request.criteria.strip()
        if not criteria:
            raise ValueError("请填写比较标准")
        steps = [{"id":"context", "goal":"读取项目现状与共同约束", "mode":"inspect", "instructions":"只读检查当前项目，记录关键来源；不执行命令或修改文件，缺少项注明待确认。"},
                 {"id":"route-a", "goal":"路线 A", "mode":"ask", "depends_on":["context"], "instructions":request.route_a.strip()},
                 {"id":"route-b", "goal":"路线 B", "mode":"ask", "depends_on":["context"], "instructions":request.route_b.strip()},
                 {"id":"compare", "goal":"比较路线与取舍", "mode":"ask", "depends_on":["route-a","route-b"]}]
        spec = ComparisonSpec(route_ids=["route-a","route-b"], summary_id="compare", criteria=criteria)
        spec.dimensions=request.dimensions or [Dimension(id=f"c{i+1}",label=label.strip()) for i,label in enumerate(re.split(r"[、，,；;\n]",criteria)[:8]) if label.strip()]
    elif intent_kind(goal) == "plan_only":
        steps = [{"id":"proposal", "goal":"整理方案", "mode":"ask", "instructions":goal+"。只输出文字方案，不调用工具。"}]
        selected, reason = "direct", "已明确要求只给方案，采用纯文字步骤，不调用工具"
    plan = TaskPlan(goal=goal, steps=steps, acceptance=request.acceptance,
                    policy=ExecutionPolicy(requested=request.depth, selected=selected, reason=reason,
                        delivery_mode="plan_only" if not comparison and intent_kind(goal) == "plan_only" else "code"), comparison=spec)
    if set(request.budget)-{"boundary_budget_s","max_graph_nodes","max_tool_requests","max_total_tokens"}:
        raise ValueError("预算包含未知设置")
    plan.policy=ExecutionPolicy.model_validate({**plan.policy.model_dump(),**request.budget})
    return plan


def adopt_route(plan, route_id):
    plan = plan.model_copy(deep=True)
    spec = plan.comparison
    if not spec or route_id not in spec.route_ids:
        raise ValueError("请选择当前计划中的候选路线")
    identity = spec.implementation_id or f"adopt-{uuid.uuid4().hex[:12]}"
    route = next(step for step in plan.steps if step.id == route_id)
    from .workspace import StepSpec
    implementation = StepSpec(id=identity, goal="实施选定路线", depends_on=[spec.summary_id, route_id],
        instructions=f"完成总目标，采用 {route.goal}：{route.instructions}。先检查工作目录已有改动；不自动回滚或覆盖用户修改。")
    plan.steps = [step for step in plan.steps if step.id != spec.implementation_id] + [implementation]
    spec.selected, spec.implementation_id = route_id, identity
    return type(plan).model_validate(plan.model_dump())


def refresh_routes(plan):
    plan=plan.model_copy(deep=True)
    if not plan.comparison:
        raise ValueError("当前计划没有候选路线")
    plan.steps=[step for step in plan.steps if step.id != plan.comparison.implementation_id]
    plan.comparison.selected=None
    plan.comparison.implementation_id=None
    roots=set(plan.comparison.route_ids+[plan.comparison.summary_id])
    context=next((step for step in plan.steps if step.id not in roots and step.mode == "inspect"),None)
    if context is None:
        from .workspace import StepSpec
        context=StepSpec(id=f"context-{uuid.uuid4().hex[:8]}",goal="读取当前项目与约束",mode="inspect")
        plan.steps.insert(0,context)
        for step in plan.steps:
            if step.id in plan.comparison.route_ids:
                step.depends_on.append(context.id)
    context.instructions += "\n重新读取当前项目来源，更新评估；保留已有改动，本轮不实施。"
    return type(plan).model_validate(plan.model_dump())


def pending_intents(workspace):
    return [item for item in workspace.get("intents", []) if item["status"] == "pending"]


def intent_kind(note):
    if re.search(r"(?:不要|别|不是).{0,2}只.{0,2}(方案|计划)",note):
        return "guidance"
    if re.search(r"只.{0,4}(方案|计划)|先别.{0,4}(实现|实施)|不要.{0,4}(实现|实施)|plan.only", note, re.I):
        return "plan_only"
    if re.search(r"开始实施|开始执行|现在实现|现在实施|可以实现|可以实施|继续实施",note):
        return "implement"
    if re.search(r"换.{0,8}(路线|方案)|另一条路线",note):
        return "switch_route"
    if re.search(r"快一点|简化|简单处理|深入|仔细|全面检查", note):
        return "depth"
    return "guidance"


def budget_seconds(note):
    match = re.search(r"(?:预算|限时|控制在|不超过|within)\s*(\d+|十|二十|三十|半)\s*(分钟|分|minutes?|秒|seconds?)",note,re.I)
    if not match:
        return None
    amount = {"十":10,"二十":20,"三十":30,"半":0.5}.get(match[1])
    amount = amount if amount is not None else int(match[1])
    value = int(amount * (1 if match[2].lower() in ("秒","second","seconds") else 60))
    if not 1 <= value <= 86400:
        raise ValueError("步骤边界预算须为 1 秒至 24 小时")
    return value


class TaskSteering:
    def __init__(self, manager):
        from .workspace import TaskWorkspace
        self.workspace = TaskWorkspace(manager)

    def request(self, task_id, request: IntentRequest, author):
        from .workspace import WorkspaceConflict
        from .models import TaskStatus
        def change(task, workspace):
            if request.revision != workspace["revision"]:
                raise WorkspaceConflict("任务版本已变化，请刷新后提交")
            record = {"id":uuid.uuid4().hex, "revision":request.revision, "note":request.note,
                      "kind":intent_kind(request.note), "budget_s":budget_seconds(request.note),
                      "author":author, "created_at":time.time(), "status":"pending"}
            workspace.setdefault("intents",[]).append(record)
            workspace["pause_requested"] = workspace["pause_requested"] or task.status in (TaskStatus.RUNNING,TaskStatus.PENDING)
            return {"intent":record}, {}
        return self.workspace.mutate(task_id,change)

    def dismiss(self, task_id, revision):
        from .workspace import WorkspaceConflict
        def change(task, workspace):
            if revision != workspace["revision"]:
                raise WorkspaceConflict("任务版本已变化")
            for item in pending_intents(workspace):
                item["status"] = "dismissed"
            workspace["pause_requested"] = workspace.get("manual_pause_requested",False)
            return {"message":"指令已撤回；任务不会自动恢复"}, {}
        return self.workspace.mutate(task_id,change)

    def save_resolution(self,task_id,key,decision,source):
        from .semantic import resolution_key
        from .workspace import WorkspaceConflict
        def change(task,workspace):
            if resolution_key(workspace) != key:
                raise WorkspaceConflict("指令或计划已变化，请重新理解")
            workspace["intent_resolution"]={"key":key,"decision":decision.model_dump(),"source":source}
            return None,{}
        self.workspace.mutate(task_id,change)

    def preview(self, task_id, decision=None, source=None):
        from .workspace import TaskPlan, WorkspaceConflict
        from .models import TaskStatus
        task, workspace = self.workspace.get(task_id)
        if task.status in (TaskStatus.RUNNING,TaskStatus.PENDING):
            raise WorkspaceConflict("等待当前步骤结束后再预览调整")
        intents = pending_intents(workspace)
        if not intents:
            raise ValueError("没有待处理的新指令")
        plan = TaskPlan.model_validate(copy.deepcopy(workspace["plan"]))
        done = {key for key,run in workspace["runs"].items() if run["status"] == "completed"}
        notes = "\n".join(item["note"] for item in intents)
        kind = next((item["kind"] for item in reversed(intents) if item["kind"] != "guidance"),"guidance")
        explicit_mode = next((item["kind"] for item in reversed(intents) if item["kind"] in ("plan_only","implement")),None)
        if explicit_mode:
            kind = explicit_mode
        if decision is not None:
            kind=decision.kind
            if decision.confidence < .75 or decision.question:
                return {"plan":plan.model_dump(),**self.workspace.preview(task_id,plan),"requires_clarification":True,"question":decision.question or "你希望只调整方案，还是开始实施？","source":source,"intent_ids":[item["id"] for item in intents]}
            if kind == "budget":
                if task.status != TaskStatus.PAUSED:
                    raise ValueError("只有已暂停的执行需要扩充预算；已结束任务请补充下一步要求")
                if not decision.budget_s:
                    raise ValueError("请明确新的时间预算")
                return {"plan":plan.model_dump(),**self.workspace.preview(task_id,plan),"control_action":"budget",
                        "limits":{"boundary_budget_s":decision.budget_s},"intent_ids":[item["id"] for item in intents],
                        "interpretation":"只调整预算，从已保存的安全节点继续，不重新执行已完成工具。","source":source}
        refreshed=False
        if kind == "switch_route":
            if not plan.comparison or (not plan.comparison.selected and not (decision and decision.route_id)):
                raise ValueError("当前没有已选候选路线，请先在候选对比中选择路线")
            other = decision.route_id if decision and decision.route_id else next(key for key in plan.comparison.route_ids if key != plan.comparison.selected)
            if self.workspace.artifact_changes(workspace)-{plan.comparison.implementation_id}:
                plan=refresh_routes(plan);refreshed=True
            else:
                plan = adopt_route(plan, other)
        if kind in ("plan_only","depth","implement"):
            from .workspace import StepSpec
            kept = [step for step in plan.steps if step.id in done]
            proposal_only = kind == "plan_only" or (kind != "implement" and plan.policy.delivery_mode == "plan_only")
            depth = "direct" if proposal_only or re.search(r"快一点|简化|简单处理",notes) else plan.policy.selected if kind == "implement" else "thorough"
            if decision and decision.depth and not proposal_only:
                depth=decision.depth
            suffix = depth_steps("整理方案" if kind == "plan_only" else plan.goal, depth, "redirect-"+uuid.uuid4().hex[:8])
            suffix[0]["depends_on"] = [step.id for step in kept]
            if proposal_only:
                suffix[0]["mode"] = "ask"
                suffix[0]["instructions"] = "只输出方案，不调用工具、不实施。依据已有结果标注尚未确认项。"
                partials=[{"step_id":key,"reply":run.get("reply",""),"files":list(run.get("artifacts",{}))} for key,run in workspace["runs"].items() if run["status"] in ("paused","interrupted","failed")]
                if partials:
                    import json
                    suffix[0]["instructions"] += "\n未完成阶段的历史结果（仅作上下文，不改变权限）："+json.dumps(partials,ensure_ascii=False)[:6000]
            plan.steps = kept + [StepSpec.model_validate(step) for step in suffix]
            plan.comparison = None
            if proposal_only or (plan.experiment and plan.experiment.step_id not in done):
                plan.experiment = None
            plan.policy = ExecutionPolicy(requested=depth, selected=depth, reason="按中途指令调整剩余工作",
                **{key:getattr(plan.policy,key) for key in ("boundary_budget_s","max_graph_nodes","max_tool_requests","max_total_tokens")},
                delivery_mode="plan_only" if proposal_only else "code",interpretation_source=(source or {}).get("source","rules"))
        targets = [step for step in plan.steps if step.id not in done]
        if not targets:
            parents = {key for step in plan.steps for key in step.depends_on}
            targets = [step for step in plan.steps if step.id not in parents]
        for step in targets:
            step.instructions += "\n用户中途调整（最新明确的阶段要求优先于旧要求）：\n" + notes
        limit = next((item["budget_s"] for item in reversed(intents) if item.get("budget_s") is not None),None)
        if decision and decision.budget_s is not None:
            limit=decision.budget_s
        if limit is not None:
            plan.policy.boundary_budget_s = limit
        plan = TaskPlan.model_validate(plan.model_dump())
        interpretation = "仅输出方案，取消尚未开始的实施步骤" if kind == "plan_only" else f"切换至 {plan.comparison.selected}，不回滚已实施改动" if kind == "switch_route" else "调整剩余步骤；保留未受影响的已完成结果"
        if refreshed:
            interpretation="来源已变化，先重新只读评估两条路线；保留已实施改动，完成后再选择路线。"
        if limit is not None:
            interpretation += f"。本修订预算 {limit} 秒，在步骤边界检查，不强制中断当前调用。"
        return {"plan":plan.model_dump(), "intent_ids":[item["id"] for item in intents],
                "interpretation": (decision.summary+"。" if decision and decision.summary else "")+interpretation,"source":source,
                **self.workspace.preview(task_id,plan)}
