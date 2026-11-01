import { useEffect, useRef, useState } from "react";
import { FileText, RefreshCw, Check, GitBranch, Send, ListTodo } from "../../lib/icons";
import { Button } from "../ui";
import Markdown from "../Markdown";
import { deliveryState, finalResults } from "../../lib/taskDelivery";
import { inspectTaskArtifact, submitDeliveryReview, previewDeliveryFeedback, type FeedbackDraft, type TaskArtifactPreview, type WorkspaceTask } from "../../lib/taskWorkspace";

type Target = { step: string; path: string };
type Props = { task: WorkspaceTask; onUpdated: () => Promise<void>; onFeedbackDraft: (draft: FeedbackDraft) => void };
const reviewLabels = { pending: "等待检查", accepted: "用户已确认完成", changes_requested: "需要修改" };

export function TaskDeliverables({ task, onUpdated, onFeedbackDraft }: Props) {
  const workspace = task.metadata.workspace!;
  const [selected, setSelected] = useState<Target | null>(null);
  const [preview, setPreview] = useState<TaskArtifactPreview | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [note, setNote] = useState("");
  const [retry, setRetry] = useState(0);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const contentRef = useRef<HTMLDivElement>(null);
  const state = deliveryState(task);
  const idle = !["running", "pending"].includes(task.status) && !workspace.intents?.some(item => item.status === "pending");
  const results = finalResults(task);
  const unfinished = workspace.plan.steps.filter(step => workspace.runs[step.id]?.status !== "completed");
  const files = workspace.plan.steps.flatMap(step => Object.keys(workspace.runs[step.id]?.artifacts || {}).map(path => ({ step, path })));
  const completed = workspace.plan.steps.filter(step => workspace.runs[step.id]?.status === "completed");
  const chosen = workspace.plan.steps.find(step => step.id === selected?.step);
  useEffect(() => { setSelected(null); setPreview(null); setError(""); setNotice(""); setNote(""); }, [task.task_id, workspace.revision]);
  useEffect(() => {
    setPreview(null); setLoading(false);
    if (!selected?.path) return;
    const controller = new AbortController();
    setLoading(true); setError("");
    inspectTaskArtifact(task.task_id, selected.step, selected.path, controller.signal)
      .then(data => { if (!controller.signal.aborted) setPreview(data); })
      .catch(reason => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : String(reason)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [task.task_id, selected, retry, workspace.revision]);
  const choose = (target: Target | null) => { setSelected(target); setNote(""); setError(""); setNotice(""); requestAnimationFrame(() => contentRef.current?.scrollIntoView({ block: "start" })); };
  const review = async (status: "accepted" | "changes_requested", makeDraft = false) => {
    setBusy(true); setError(""); setNotice("");
    try {
      const target = status === "accepted" ? {} : { step_id: selected?.step, path: selected?.path };
      if (makeDraft && selected) {
        const draft = await previewDeliveryFeedback(task.task_id, { revision: workspace.revision, note, step_id: selected.step, path: selected.path });
        await onUpdated(); onFeedbackDraft(draft);
      } else {
        await submitDeliveryReview(task.task_id, { revision: workspace.revision, status, note, ...target });
        await onUpdated(); setNotice(status === "accepted" ? "已确认本版交付完成。" : "修改意见已记录，尚未开始执行。");
      }
      setNote("");
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  };
  return <section className="task-delivery" aria-label="交付与反馈">
    <header className="delivery-header"><div><span className="task-eyebrow">DELIVERY · R{workspace.revision}</span><h4>交付与反馈</h4><p>检查结果，留下修改意见，或确认本版交付完成。</p></div><span className={"delivery-review-badge " + state}>{reviewLabels[state]}</span></header>
    <div className="delivery-workbench">
      <nav className="delivery-index" aria-label="交付内容"><button className={!selected ? "active" : ""} onClick={() => choose(null)}><ListTodo size={15} /><span>结果总览<small>{results.length} 份末端结果 · {files.length} 份文件</small></span></button>
        {completed.length > 0 && <h5>步骤结果</h5>}{completed.map(step => <button key={step.id} className={selected?.step === step.id && !selected.path ? "active" : ""} onClick={() => choose({ step: step.id, path: "" })}><GitBranch size={14} /><span>{step.goal}<small>来自修订 {workspace.runs[step.id].revision}</small></span></button>)}
        {files.length > 0 && <h5>交付文件</h5>}{files.map(file => <button key={`${file.step.id}:${file.path}`} className={selected?.step === file.step.id && selected.path === file.path ? "active" : ""} onClick={() => choose({ step: file.step.id, path: file.path })}><FileText size={14} /><span>{file.path}<small>{file.step.goal}</small></span></button>)}
      </nav>
      <div ref={contentRef} className="delivery-content">
        {!selected ? <><div className="delivery-result-title"><h4>最终答复</h4><span>依据依赖图汇集末端步骤结果</span></div>{results.length ? results.map(step => <article className="delivery-answer" key={step.id}><h5>{step.goal}</h5><Markdown text={workspace.runs[step.id].reply || "此步骤以文件交付，请从左侧选择文件检查。"} /><button className="delivery-text-action" onClick={() => choose({ step: step.id, path: "" })}>针对这份结果提出修改</button></article>) : <p className="task-center-hint">最终结果尚未完成，可先检查左侧已有的步骤结果。</p>}
          <div className="delivery-checklist"><h5>尚未完成</h5>{unfinished.length ? unfinished.map(step => <p key={step.id}>{step.goal}<small>{workspace.runs[step.id]?.error || "此步骤尚未完成"}</small></p>) : <p>全部计划步骤已执行完成，内容质量仍需检查。</p>}<h5>验收要求</h5>{workspace.plan.acceptance.length ? workspace.plan.acceptance.map((text,index) => <p key={index}>○ {text}</p>) : <p>未填写额外验收要求。</p>}</div></> : <><div className="delivery-result-title"><h4>{selected.path || chosen?.goal}</h4>{selected.path && <button title="重新检查文件" disabled={loading} onClick={() => setRetry(value => value + 1)}><RefreshCw size={14} /></button>}</div><p className="task-center-hint">生产步骤：{chosen?.goal} · 来源修订 {workspace.runs[selected.step]?.revision}</p>
          {selected.path ? <div className="delivery-file-preview" role="region" aria-label="交付物预览">{loading && <p>正在读取并核对文件…</p>}{preview && <><small>{preview.size.toLocaleString()} 字节 · 读取时指纹一致 · SHA-256 {preview.sha256.slice(0,12)}</small>{preview.kind === "text" ? <pre>{preview.text}</pre> : <p>二进制文件仅显示元信息，请在工作目录中打开。</p>}{preview.truncated && <small>仅预览前 64 KiB，已核对完整文件指纹。</small>}</>}</div> : <article className="delivery-answer"><Markdown text={workspace.runs[selected.step]?.reply || "该步骤未提供文字答复，请查看其交付文件。"} /></article>}
        </>}
        {error && <p className="task-center-error" role="alert">{error}</p>}{notice && <p className="delivery-notice" role="status">{notice}</p>}
        <div className="delivery-feedback"><label>{selected ? "你希望这份结果如何修改？" : "整体验收意见"}<textarea disabled={busy || !idle} value={note} onChange={event => setNote(event.target.value)} maxLength={4000} placeholder={selected ? "例如：补充信息来源，并把建议按优先级排序…" : "记录检查结论；针对具体内容修改，请先选择左侧结果或文件。"} /></label><div className="delivery-feedback-actions"><span>{selected ? "反馈关联当前结果与版本" : `针对修订 ${workspace.revision}`}</span><Button size="sm" variant="ghost" disabled={busy || !idle || !note.trim()} onClick={() => void review("changes_requested")}>记录修改意见</Button>{selected && <Button size="sm" variant="primary" icon={<Send />} disabled={busy || !idle || !note.trim()} onClick={() => void review("changes_requested", true)}>记录并预览修改</Button>}</div></div>
        {!selected && <div className="delivery-accept"><p>确认表示你已检查这版结果。后续修订需要重新验收。</p><Button icon={<Check />} variant="primary" disabled={busy || !idle || task.status !== "completed" || state === "accepted"} onClick={() => void review("accepted")}>{state === "accepted" ? "本版已确认完成" : "确认本版交付完成"}</Button></div>}
      </div>
    </div>
    {(workspace.reviews?.length || 0) > 0 && <details className="delivery-review-history"><summary>反馈与验收记录 · {workspace.reviews!.length}</summary>{[...workspace.reviews!].reverse().map(item => <article key={item.id}><div><strong>{reviewLabels[item.status]}</strong><span>修订 {item.revision} · {new Date(item.created_at * 1000).toLocaleString()}</span></div>{(item.path || item.step_id) && <small>关联：{item.path || workspace.plan.steps.find(step => step.id === item.step_id)?.goal || item.step_id}</small>}{item.note && <p>{item.note}</p>}{item.applied_revision && <small>已关联修订 {item.applied_revision}</small>}</article>)}</details>}
  </section>;
}
