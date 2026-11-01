import type {TaskPlan,StepRun} from './taskWorkspace';

// Show completed terminal answers once. Intermediate results stay under progress.
export function taskResultSteps(plan:TaskPlan,runs:Record<string,StepRun>){
  const hasChild=new Set(plan.steps.flatMap(step=>step.depends_on));
  return plan.steps.filter(step=>!hasChild.has(step.id) && runs[step.id]?.status==='completed');
}
