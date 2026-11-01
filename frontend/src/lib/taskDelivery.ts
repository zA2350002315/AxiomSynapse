import type { WorkspaceTask } from "./taskWorkspace";

export function deliveryState(task: WorkspaceTask) {
  const workspace = task.metadata.workspace;
  const reviews = workspace?.reviews?.filter(item => item.revision === workspace.revision) || [];
  const review = reviews[reviews.length - 1];
  if (review?.status === "accepted" && task.status === "completed") return "accepted";
  if (review?.status === "changes_requested") return "changes_requested";
  return "pending";
}

export function finalResults(task: WorkspaceTask) {
  const workspace = task.metadata.workspace;
  if (!workspace) return [];
  const parents = new Set(workspace.plan.steps.flatMap(step => step.depends_on));
  return workspace.plan.steps.filter(step => !parents.has(step.id) && workspace.runs[step.id]?.status === "completed");
}
