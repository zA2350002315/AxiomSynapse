import { useEffect, useRef, useState } from "react";
import { Button } from "../ui";
import { Plus, GitBranch } from "../../lib/icons";
import { downstreamOf, taskLayers } from "../../lib/taskMap";
import { appendPlanStep, removePlanStep } from "../../lib/taskPlan";
import type { TaskPlan, TaskStep } from "../../lib/taskWorkspace";
import { ExperimentFields } from "./TaskExperiment";

type Props = { plan: TaskPlan; disabled: boolean; initialStep?: string; onChange: (plan: TaskPlan) => void };

export function TaskPlanEditor({ plan, disabled, initialStep, onChange }: Props) {
  const fields = useRef<Record<string, HTMLTextAreaElement | null>>({});
  const [active, setActive] = useState<string | null>(initialStep || plan.steps[0]?.id || null);
  useEffect(() => { if (initialStep) setActive(initialStep); }, [initialStep]);
  const patch = (id: string, change: Partial<TaskStep>) => onChange({ ...plan, steps: plan.steps.map(step => step.id === id ? { ...step, ...change } : step) });
  const add = (parent?: string) => {
    const id = `step-${crypto.randomUUID()}`;
    onChange(appendPlanStep(plan, id, parent));
    setActive(id);
    requestAnimationFrame(() => fields.current[id]?.focus());
  };
  return <section className="task-plan-editor" aria-label="整体计划编辑器">
    <div className="task-plan-editor-intro"><strong>调整计划</strong><p>新增路线、改变依赖或补充交付物，预览后再执行。已有步骤保留原来的身份和结果来源。</p></div>
    <label>总目标<textarea disabled={disabled} value={plan.goal} onChange={event => onChange({ ...plan, goal: event.target.value })} /></label>
    {plan.experiment && <><ExperimentFields value={plan.experiment} disabled={disabled} onChange={settings => onChange({ ...plan, experiment: { ...plan.experiment!, ...settings } })} /><Button size="sm" variant="ghost" disabled={disabled} onClick={() => onChange({ ...plan, experiment: null })}>移除实验门槛，按普通计划推进</Button></>}
    <div className="task-plan-editor-steps">{taskLayers(plan).flat().map((step, index) => {
      const excluded = downstreamOf(plan, step.id);
      const dependents = plan.steps.filter(item => item.depends_on.includes(step.id));
      const removeReason = plan.steps.length === 1 ? "至少保留一个步骤" : dependents.length ? `请先调整下游依赖：${dependents.map(item => item.goal || "未命名步骤").join("、")}` : "移除此步骤，不删除已产生的文件";
      return <details className="task-plan-editor-step" key={step.id} open={active === step.id}>
        <summary onClick={event => { event.preventDefault(); setActive(active === step.id ? null : step.id); }}><span>{String(index + 1).padStart(2, "0")}</span><strong>{step.goal || "填写新步骤"}</strong><small>{step.depends_on.length ? `${step.depends_on.length} 个上游` : "独立开始"}</small></summary>
        <div className="task-plan-editor-step-heading"><span>步骤 {String(index + 1).padStart(2, "0")}</span><button type="button" disabled={disabled || plan.steps.length === 1 || !!dependents.length} title={removeReason} aria-label={`移除步骤 ${index + 1}`} onClick={() => onChange(removePlanStep(plan, step.id))}>移除</button></div>
        <label>步骤要求<textarea ref={element => { fields.current[step.id] = element; }} disabled={disabled} value={step.goal} placeholder="这一步要完成什么？" onChange={event => patch(step.id, { goal: event.target.value })} /></label>
        <label>步骤执行方式<select disabled={disabled} value={step.mode || "code"} onChange={event => { const mode=event.target.value as "ask" | "code" | "inspect"; onChange({ ...plan, steps:plan.steps.map(item => item.id === step.id ? { ...item, mode } : item), policy:plan.policy && mode === "code" ? { ...plan.policy, delivery_mode:"code" } : plan.policy }); }}><option value="code">可以调用工具</option><option value="inspect">只读检查，不执行命令或写入</option><option value="ask">只输出文字，不调用工具</option></select></label>
        {step.instructions && <label>补充执行要求<textarea disabled={disabled} value={step.instructions} onChange={event => patch(step.id, { instructions: event.target.value })} /></label>}
        <fieldset className="task-dependency-editor" disabled={disabled}><legend>开始前需要</legend>
          {plan.steps.filter(candidate => !excluded.has(candidate.id)).map(candidate => <label key={candidate.id}><input type="checkbox" checked={step.depends_on.includes(candidate.id)} onChange={event => patch(step.id, { depends_on: event.target.checked ? [...step.depends_on, candidate.id] : step.depends_on.filter(id => id !== candidate.id) })} />{candidate.goal || "未命名步骤"}</label>)}
          {plan.steps.every(candidate => excluded.has(candidate.id)) && <p>没有可选上游，这一步可直接开始。</p>}
        </fieldset>
        <label>交付文件（每行一个）<textarea disabled={disabled} value={step.outputs.join("\n")} placeholder="例如：reports/analysis.md" onChange={event => patch(step.id, { outputs: event.target.value.split("\n") })} /></label>
        <Button size="sm" variant="ghost" icon={<GitBranch />} disabled={disabled} onClick={() => add(step.id)}>添加后续步骤</Button>
      </details>;
    })}</div>
    <Button size="sm" variant="ghost" icon={<Plus />} disabled={disabled} onClick={() => add()}>添加独立步骤</Button>
    <label>验收要求（每行一项）<textarea disabled={disabled} value={plan.acceptance.join("\n")} onChange={event => onChange({ ...plan, acceptance: event.target.value.split("\n") })} /></label>
    <p className="task-center-hint">修改总目标或验收要求会让全部步骤重新执行；移除步骤不会删除它已生成的文件。</p>
  </section>;
}
