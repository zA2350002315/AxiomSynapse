"""Bounded structured model decisions; no model-produced executable control code."""
import asyncio
import hashlib
import json
from typing import Literal

from pydantic import BaseModel,ConfigDict,Field


class PlanClarification(ValueError):
    pass


class Stage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=1,max_length=500)
    instructions: str = Field(default="",max_length=1500)
    mode: Literal["ask","code","inspect"] = "code"
    after: list[int] = Field(default_factory=list,max_length=8)


class PlanDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    depth: Literal["direct","balanced","thorough"]
    reason: str = Field(min_length=1,max_length=500)
    stages: list[Stage] = Field(min_length=1,max_length=8)
    delivery_mode: Literal["code","plan_only"] = "code"
    question: str = Field(default="",max_length=500)


class IntentDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["guidance","plan_only","implement","depth","switch_route","budget"]
    depth: Literal["direct","balanced","thorough"] | None = None
    budget_s: int | None = Field(default=None,ge=1,le=86400)
    route_id: str | None = None
    summary: str = Field(default="",max_length=800)
    confidence: float = Field(default=1,ge=0,le=1,allow_inf_nan=False)
    question: str = Field(default="",max_length=500)


async def consult(agent,purpose,payload,schema):
    if agent is None or not getattr(agent,"router",None):
        return None,{"source":"rules","reason":"模型未就绪，使用可解释规则"}
    from app.bootstrap import await_engine
    prompt = ("你是任务执行控制器。只返回符合给定 schema 的 JSON，不返回推理过程，不调用工具。"
              "用户原始要求高于历史片段。不要自行扩展权限或猜测目标；存在关键歧义时提出一个具体问题。"
              "计划须对应实际任务，简单任务减少步骤；纯文字方案用 ask，只读检查用 inspect，执行命令或修改工作区用 code。"
              "改意图时综合所有新要求，最新明确要求优先；快一点不会自动解除只给方案。"
              "时间预算以秒表示，路线 ID 必须来自已给出的候选。\n任务："+purpose+
              "\nJSON schema："+json.dumps(schema.model_json_schema(),ensure_ascii=False))
    try:
        async with asyncio.timeout(35):
            result = await await_engine(agent.router.chat([{"role":"system","content":prompt},
                {"role":"user","content":json.dumps(payload,ensure_ascii=False)}],model=agent.model,max_tokens=2200))
        text = (result.content or "").strip()
        if text.startswith("```"):
            text = "\n".join(text.splitlines()[1:-1])
        decision = schema.model_validate(json.loads(text))
        usage = getattr(result,"usage",None) or {}
        return decision,{"source":"model","model":agent.model,"usage":{key:value for key,value in usage.items() if key in ("prompt_tokens","completion_tokens","total_tokens") and isinstance(value,(int,float))}}
    except Exception:
        return None,{"source":"rules","reason":"模型解析不可用或输出不符合约定，使用规则；可手动校正"}


async def plan_with_model(request,agent):
    from .steering import build_plan,intent_kind
    from .workspace import StepSpec,TaskPlan
    plan = build_plan(request)
    if not request.smart or request.steps or plan.comparison or intent_kind(request.goal) == "plan_only":
        return plan
    decision,source = await consult(agent,"安排任务执行深度与具体步骤",request.model_dump(),PlanDecision)
    if decision is None:
        plan.policy.reason += "。"+source["reason"]
        return plan
    if decision.question:
        raise PlanClarification(decision.question)
    selected = decision.depth if request.depth == "auto" else request.depth
    maximum = {"direct":1,"balanced":5,"thorough":8}[selected]
    if len(decision.stages) > maximum:
        plan.policy.reason += "。模型拆分超过所选深度，保留受控安排"
        return plan
    stages=[]
    for index,stage in enumerate(decision.stages,1):
        if any(parent < 1 or parent >= index for parent in stage.after):
            plan.policy.reason += "。模型依赖不符合约定，保留受控安排"
            return plan
        stages.append(StepSpec(id=f"step-{index}",goal=stage.goal,instructions=stage.instructions,
            mode="ask" if decision.delivery_mode == "plan_only" else stage.mode,
            depends_on=[f"step-{parent}" for parent in stage.after]))
    plan.steps=stages
    plan.policy.selected=selected
    plan.policy.reason=decision.reason
    plan.policy.delivery_mode=decision.delivery_mode
    plan.policy.interpretation_source="model"
    plan.policy.planning_usage=source.get("usage",{})
    return TaskPlan.model_validate(plan.model_dump())


def resolution_key(workspace):
    from .steering import pending_intents
    payload={"revision":workspace["revision"],"plan":workspace["plan"],"intents":pending_intents(workspace)}
    return hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


async def resolve_intents(workspace,agent,override=None):
    from .steering import pending_intents,intent_kind,budget_seconds
    if override is not None:
        decision=IntentDecision.model_validate({**override,"confidence":1,"question":""})
        return decision,{"source":"manual"}
    key=resolution_key(workspace)
    cached=workspace.get("intent_resolution") or {}
    if cached.get("key") == key:
        return IntentDecision.model_validate(cached["decision"]),{**cached["source"],"cached":True}
    intents=pending_intents(workspace)
    decision,source=await consult(agent,"理解中途调整；不修改已完成结果",{
        "goal":workspace["plan"]["goal"],"delivery_mode":workspace["plan"].get("policy",{}).get("delivery_mode","code"),
        "steps":[{"id":step["id"],"goal":step["goal"],"status":workspace["runs"].get(step["id"],{}).get("status","pending")} for step in workspace["plan"]["steps"]],
        "comparison":workspace["plan"].get("comparison"),"new_instructions":[item["note"] for item in intents]},IntentDecision)
    if decision is None:
        note="\n".join(item["note"] for item in intents)
        kind=next((item["kind"] for item in reversed(intents) if item["kind"] != "guidance"),"guidance")
        budget=next((item.get("budget_s") for item in reversed(intents) if item.get("budget_s")),None)
        if budget and kind == "guidance" and not any(word in note for word in ("方案","实现","来源","路线","不要","代码")):
            kind="budget"
        decision=IntentDecision(kind=kind,budget_s=budget,summary="按明确规则识别；未识别文字作为后续补充要求")
    explicit=next((intent_kind(item["note"]) for item in reversed(intents) if intent_kind(item["note"]) in ("plan_only","implement")),None)
    if explicit and source["source"] != "manual":
        decision.kind=explicit
    return decision,source
