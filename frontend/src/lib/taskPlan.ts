import type { ExperimentSpec, TaskPlan } from "./taskWorkspace";

export function withExperiment(plan: TaskPlan, settings: Omit<ExperimentSpec, "step_id" | "evidence_path">, id: string): TaskPlan {
  if (plan.steps.some(step => step.id === id)) throw new Error("实验步骤 ID 已存在");
  const evidence_path = `.synapse/experiments/${id}.json`;
  return { ...plan, experiment: { ...settings, step_id: id, evidence_path }, steps: [
    { id, goal: "验证关键假设", depends_on: [], outputs: [evidence_path] },
    ...plan.steps.map(step => ({ ...step, depends_on: step.depends_on.length ? [...step.depends_on] : [id] })),
  ] };
}

export function planFromText(goal: string, steps: string, acceptance: string): TaskPlan {
  const goals = steps.split("\n").map(line => line.trim()).filter(Boolean);
  if (!goals.length) goals.push(goal.trim());
  return { goal: goal.trim(), acceptance: acceptance.split("\n").map(line => line.trim()).filter(Boolean),
    steps: goals.map((text, index) => ({ id: `step-${index + 1}`, goal: text,
      depends_on: index ? [`step-${index}`] : [], outputs: [] })) };
}

export function appendPlanStep(plan: TaskPlan, id: string, parent?: string): TaskPlan {
  if (plan.steps.some(step => step.id === id)) throw new Error("步骤 ID 已存在");
  if (parent && !plan.steps.some(step => step.id === parent)) throw new Error("上游步骤不存在");
  return { ...plan, steps: [...plan.steps, { id, goal: "", depends_on: parent ? [parent] : [], outputs: [] }] };
}

export function removePlanStep(plan: TaskPlan, id: string): TaskPlan {
  if (plan.steps.length === 1) throw new Error("至少保留一个步骤");
  if (plan.steps.some(step => step.depends_on.includes(id))) throw new Error("请先调整依赖此步骤的下游步骤");
  return { ...plan, steps: plan.steps.filter(step => step.id !== id) };
}

export function cleanTaskPlan(plan: TaskPlan): TaskPlan {
  const clean = { ...plan, goal: plan.goal.trim(), acceptance: plan.acceptance.map(text => text.trim()).filter(Boolean),
    steps: plan.steps.map(step => ({ ...step, goal: step.goal.trim(), outputs: step.outputs.map(path => path.trim()).filter(Boolean) })) };
  if (!clean.goal || clean.steps.some(step => !step.goal)) throw new Error("请填写总目标和每个步骤的要求");
  return clean;
}
