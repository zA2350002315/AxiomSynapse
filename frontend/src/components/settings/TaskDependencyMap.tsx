import { useMemo } from "react";
import { Check, Loader2, GitBranch, AlertCircle, Target } from "../../lib/icons";
import { taskLayers } from "../../lib/taskMap";
import type { RevisionImpact, WorkspaceTask, TaskPlan } from "../../lib/taskWorkspace";

type Props = { task: WorkspaceTask; plan?: TaskPlan; impact: RevisionImpact | null; selected: string | null; onSelect: (id: string) => void };
const WIDTH = 168, HEIGHT = 80, GAP_X = 52, GAP_Y = 24, PAD = 12;

export function TaskDependencyMap({ task, plan: previewPlan, impact, selected, onSelect }: Props) {
  const workspace = task.metadata.workspace!;
  const plan = previewPlan || workspace.plan;
  const layers = useMemo(() => taskLayers(plan), [plan]);
  const rows = Math.max(...layers.map(layer => layer.length));
  const height = rows * (HEIGHT + GAP_Y) - GAP_Y + PAD * 2;
  const width = layers.length * (WIDTH + GAP_X) - GAP_X + PAD * 2;
  const positions = new Map(layers.flatMap((layer, column) => layer.map((step, row) => [step.id, {
    x: PAD + column * (WIDTH + GAP_X), y: PAD + row * (HEIGHT + GAP_Y) + (rows - layer.length) * (HEIGHT + GAP_Y) / 2,
  }] as const)));
  const current = plan.steps.find(step => workspace.runs[step.id]?.status === "running");
  return <section className="task-map" aria-label="任务依赖地图">
    <div className="task-map-heading"><strong><GitBranch size={14} />执行地图</strong><span>{plan.steps.length} 个步骤 · {previewPlan ? "修订预览" : "按依赖推进"}</span>
      {current && <button title="定位正在执行的步骤" onClick={() => onSelect(current.id)}><Target size={13} />定位当前</button>}</div>
    <div className="task-map-scroll"><div className="task-map-canvas" style={{ width, height }}>
      <svg width={width} height={height} aria-hidden="true" className="task-map-edges">
        {plan.steps.flatMap(step => step.depends_on.map(parent => {
          const from = positions.get(parent)!, to = positions.get(step.id)!;
          const x1 = from.x + WIDTH, y1 = from.y + HEIGHT / 2, x2 = to.x, y2 = to.y + HEIGHT / 2;
          const affected = impact?.invalidated.includes(step.id);
          return <path key={`${parent}:${step.id}`} className={(affected ? "affected " : "") + (task.status === "running" && workspace.runs[step.id]?.status === "running" ? "active" : "")}
            d={`M${x1},${y1} C${x1 + GAP_X / 2},${y1} ${x2 - GAP_X / 2},${y2} ${x2},${y2}`} />;
        }))}
      </svg>
      {layers.flat().map((step, index) => {
        const run = workspace.runs[step.id], position = positions.get(step.id)!;
        const running = task.status === "running" && run?.status === "running";
        const failed = ["failed", "interrupted"].includes(run?.status || "");
        const reusable = impact ? impact.reused.includes(step.id) : run?.status === "completed" && run.revision < workspace.revision;
        const affected = impact?.invalidated.includes(step.id);
        const label = affected ? "需要执行" : reusable ? "保留结果" : running ? "执行中" : failed ? "需要处理" : run?.status === "completed" ? "已完成" : run?.status === "paused" ? "已暂停" : "待执行";
        return <button key={step.id} className={"task-map-node" + (running ? " running" : "") + (failed ? " failed" : "") + (reusable ? " reused" : "") + (affected ? " affected" : "") + (selected === step.id ? " selected" : "")}
          style={{ left: position.x, top: position.y, width: WIDTH, height: HEIGHT }} aria-pressed={selected === step.id}
          title={impact?.reasons?.[step.id] || step.goal} onClick={() => onSelect(step.id)}>
          <span className="task-map-node-label"><b>{String(index + 1).padStart(2, "0")}</b>{affected ? <GitBranch size={13} /> : failed ? <AlertCircle size={13} /> : running ? <Loader2 size={13} className="task-map-spinner" /> : run?.status === "completed" ? <Check size={13} /> : <GitBranch size={13} />}</span>
          <strong>{step.goal}</strong><small>{label}</small>
        </button>;
      })}
    </div></div>
    <div className="task-map-legend"><span><i className="done" />已完成</span><span><i className="reuse" />保留结果</span>{impact && <span><i className="change" />本次执行范围</span>}<span>点击节点查看对应步骤</span></div>
  </section>;
}
