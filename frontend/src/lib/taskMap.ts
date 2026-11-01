import type { TaskPlan, WorkspaceTask } from "./taskWorkspace";
import { deliveryState } from "./taskDelivery";

export function taskLayers(plan: TaskPlan) {
  const levels = new Map<string, number>();
  const remaining = [...plan.steps];
  while (remaining.length) {
    const ready = remaining.filter(step => step.depends_on.every(id => levels.has(id)));
    if (!ready.length) throw new Error("任务依赖图包含循环或未知步骤");
    for (const step of ready) {
      levels.set(step.id, step.depends_on.length ? 1 + Math.max(...step.depends_on.map(id => levels.get(id)!)) : 0);
      remaining.splice(remaining.indexOf(step), 1);
    }
  }
  const layers: typeof plan.steps[] = [];
  for (const step of plan.steps) (layers[levels.get(step.id)!] ||= []).push(step);
  return layers;
}

export function downstreamOf(plan: TaskPlan, id: string) {
  const found = new Set([id]);
  let size;
  do {
    size = found.size;
    for (const step of plan.steps) if (step.depends_on.some(parent => found.has(parent))) found.add(step.id);
  } while (found.size !== size);
  return found;
}

export function taskInsight(task: WorkspaceTask) {
  const workspace = task.metadata.workspace;
  if (workspace?.intents?.some(item => item.status === "pending")) return task.status === "running" || task.status === "pending" ? "新的要求已收到，当前安全执行节点结束后暂停，等待预览调整。" : "新的要求等待处理，请先预览调整，或撤回指令后再继续。";
  if (task.pause_reason === "human_approval") return "先检查待审批的工具操作，再决定是否继续。";
  if (task.pause_reason === "experiment_gate") return "实验尚未证明预期改善，后续实施已暂停。检查测量记录后再调整计划。";
  if (task.pause_reason === "budget_limit" || task.pause_reason === "resource_limit") return "本修订的执行预算已达到。可更新额度，从安全检查点继续；正在执行的工具不会被强制中断。";
  if (task.status === "running") return workspace?.pause_requested ? "暂停请求已收到，当前安全执行节点结束后暂停。" : "正在推进任务，你可以离开页面，稍后回来查看结果。";
  if (task.status === "pending") return "任务已进入执行队列。";
  if (task.status === "failed") return "查看失败步骤，修订前先预览哪些结果可以保留。";
  if (task.status === "paused") return "进度已保存，可以继续执行，也可以调整步骤后再继续。";
  if (task.status === "cancelled") return "任务已停止；核对已产生的操作和文件后，可以通过修订继续。";
  if (task.status === "completed" && deliveryState(task) === "accepted") return `你已确认修订 ${workspace?.revision} 的交付完成，验收记录已保存。`;
  if (task.status === "completed" && workspace?.plan.policy?.delivery_mode === "plan_only") return "本阶段只生成了方案，未实施后续改动。检查方案后，可明确提交“开始实施”。";
  if (deliveryState(task) === "changes_requested") return "修改意见已保存，可以预览局部修订后继续。";
  const count = new Set(Object.values(workspace?.runs || {}).flatMap(run => Object.keys(run.artifacts || {}))).size;
  return count ? `已记录 ${count} 份交付物。先查看内容，再对照验收要求检查。` : "执行结果已保存，展开步骤查看结果，并对照验收要求检查。";
}
