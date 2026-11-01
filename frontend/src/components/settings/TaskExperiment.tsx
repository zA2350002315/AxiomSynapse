import { GitBranch, Check, AlertCircle } from "../../lib/icons";
import type { ExperimentSpec, WorkspaceTask } from "../../lib/taskWorkspace";

type Settings = Omit<ExperimentSpec, "step_id" | "evidence_path">;
export function ExperimentFields({ value, onChange, disabled = false }: { value: Settings; onChange: (value: Settings) => void; disabled?: boolean }) {
  return <fieldset className="experiment-fields" disabled={disabled}><legend>一次对照，达标后推进</legend>
    <label>要验证的假设<input required value={value.hypothesis} onChange={event => onChange({ ...value, hypothesis: event.target.value })} placeholder="例如：减少重复扫描能缩短构建耗时" /></label>
    <label>实验范围<textarea required value={value.scope} onChange={event => onChange({ ...value, scope: event.target.value })} placeholder="限定模块、样本和改动范围" /></label>
    <label>测量指标<input required value={value.metric} onChange={event => onChange({ ...value, metric: event.target.value })} placeholder="例如：构建耗时（毫秒）" /></label>
    <div className="experiment-threshold"><label>改善方向<select value={value.direction} onChange={event => onChange({ ...value, direction: event.target.value as Settings["direction"] })}><option value="lower">越低越好</option><option value="higher">越高越好</option></select></label><label>至少提升（%）<input type="number" required min="0.1" max="100" step="0.1" value={value.minimum_improvement} onChange={event => onChange({ ...value, minimum_improvement: Number(event.target.value) })} /></label></div>
    <p>只做一轮对照。未达标或无法测量就暂停，不自动扩大执行或反复调参。范围通过任务指令约束，工具仍使用现有工作目录与审批规则。</p>
  </fieldset>;
}

export function TaskExperiment({ task }: { task: WorkspaceTask }) {
  const spec = task.metadata.workspace?.plan.experiment;
  if (!spec) return null;
  const run = task.metadata.workspace!.runs[spec.step_id];
  const result = run?.experiment;
  const label = !result ? run?.status === "running" ? "验证中" : "等待验证" : result.status === "passed" ? "达到门槛" : result.status === "not_improved" ? "未达门槛" : "证据不足";
  return <section className="experiment-result" aria-label="前置实验"><header><strong>{result?.status === "passed" ? <Check size={15} /> : result ? <AlertCircle size={15} /> : <GitBranch size={15} />}前置实验</strong><span>{label}</span></header><h4>{spec.hypothesis}</h4><p>{spec.scope}</p><div className="experiment-values"><span>指标<b>{spec.metric}</b></span><span>基线<b>{result?.baseline ?? "—"}</b></span><span>候选<b>{result?.candidate ?? "—"}</b></span><span>提升<b>{result?.improvement == null ? "—" : `${result.improvement.toFixed(1)}%`}</b></span></div><p>通过条件：{spec.direction === "lower" ? "降低" : "提高"}至少 {spec.minimum_improvement}%。{result?.reason}</p>
    {task.pause_reason === "experiment_gate" && <p className="task-center-error">后续步骤已暂停。请检查证据并调整实验；若决定直接实施，可在计划中明确移除实验门槛。</p>}
    {result && <details><summary>测量依据与限制</summary><p>{result.method || "缺少测量方法"}</p><p>{result.observation || result.reason}</p><small>数据来自智能体生成的测量记录，门槛按数值规则判断，尚未独立复测。文件：{spec.evidence_path}</small></details>}
  </section>;
}
