import { useEffect, useState } from "react";
import { Button } from "../ui";
import { Send, GitBranch } from "../../lib/icons";
import { submitTaskIntent, previewTaskIntents, workspaceAction, type IntentInterpretation,type SteeringDraft, type WorkspaceTask } from "../../lib/taskWorkspace";

type Props = { task: WorkspaceTask; onUpdated: () => Promise<void>; onDraft: (draft: SteeringDraft) => void };
export function TaskDirection({ task, onUpdated, onDraft }: Props) {
  const workspace = task.metadata.workspace!;
  const [open,setOpen] = useState(false), [note,setNote] = useState(""), [busy,setBusy] = useState(false), [error,setError] = useState("");
  const [question,setQuestion]=useState(""),[source,setSource]=useState("");
  const [manual,setManual]=useState<IntentInterpretation>({kind:"guidance",depth:"balanced",budget_s:null,route_id:null});
  const pending = (workspace.intents || []).filter(item => item.status === "pending");
  const active = ["pending","running"].includes(task.status);
  useEffect(() => { setOpen(false); setNote(""); setError("");setQuestion("");setSource(""); },[workspace.revision]);
  const act = async (action: "send" | "preview" | "dismiss",corrected=false) => {
    setBusy(true); setError("");
    try {
      if (action === "send") { await submitTaskIntent(task.task_id,workspace.revision,note); setNote("");setQuestion(""); await onUpdated(); }
      if (action === "preview") {const result=await previewTaskIntents(task.task_id,corrected?{...manual,summary:"采用用户手动校正的方向"}:undefined);setSource(result.source?.source === "model"?"模型理解":result.source?.source === "manual"?"手动校正":"规则理解");if(result.requires_clarification){setQuestion(result.question || "请补充你的要求");setOpen(true);}else{setQuestion("");onDraft(result);}}
      if (action === "dismiss") { await workspaceAction(task.task_id,"dismiss-intents",{revision:workspace.revision}); await onUpdated(); }
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  };
  return <section className="task-direction" aria-label="调整任务方向"><button className="direction-toggle" aria-expanded={open} onClick={() => setOpen(!open)}><Send size={14} />中途改要求<span>{pending.length ? `${pending.length} 条待处理` : "保留进度，调整下一步"}</span></button>
    {(open || pending.length > 0) && <div className="direction-body">{pending.length > 0 && <div className="direction-pending"><strong>{active ? "已收到，等待安全执行节点" : "新要求已保存，等待预览调整"}</strong>{pending.map(item => <p key={item.id}>{item.note}{item.budget_s && <small>步骤边界预算：{item.budget_s / 60} 分钟，当前工具调用不会被强制中断。</small>}</p>)}<div className="task-center-actions"><Button size="sm" variant="primary" icon={<GitBranch />} disabled={busy || active} onClick={() => void act("preview")}>预览调整</Button><Button size="sm" variant="ghost" disabled={busy} onClick={() => void act("dismiss")}>撤回待处理指令</Button></div></div>}
      {question && <p role="alert" className="direction-question">{question} 可补充一句要求，或手动校正。</p>}{source && <small className="direction-source">{source} · 理解结果仅用于预览，不会直接实施</small>}
      {!!pending.length && <details className="direction-correction"><summary>手动校正本次调整</summary><label>调整方式<select disabled={busy} value={manual.kind} onChange={event=>setManual({...manual,kind:event.target.value as IntentInterpretation["kind"]})}><option value="guidance">补充后续要求</option><option value="plan_only">只给方案，不调用工具</option><option value="implement">明确开始实施</option><option value="depth">调整执行深度</option><option value="budget">只调整时间预算，保留检查点</option>{workspace.plan.comparison && <option value="switch_route">选择候选路线</option>}</select></label>{manual.kind === "depth" && <label>新的深度<select disabled={busy} value={manual.depth} onChange={event=>setManual({...manual,depth:event.target.value as IntentInterpretation["depth"]})}><option value="direct">直接完成</option><option value="balanced">标准执行</option><option value="thorough">深入执行</option></select></label>}{manual.kind === "budget" && <label>新时间预算（秒）<input type="number" disabled={busy} min="1" max="86400" value={manual.budget_s ?? ""} onChange={event=>setManual({...manual,budget_s:event.target.value?Number(event.target.value):null})} /></label>}{manual.kind === "switch_route" && <label>采用路线<select disabled={busy} value={manual.route_id || ""} onChange={event=>setManual({...manual,route_id:event.target.value})}><option value="">选择路线</option>{workspace.plan.comparison?.route_ids.map(id=><option key={id} value={id}>{workspace.plan.steps.find(step=>step.id === id)?.goal}</option>)}</select></label>}<Button size="sm" disabled={busy || active || (manual.kind === "budget" && !manual.budget_s) || (manual.kind === "switch_route" && !manual.route_id)} onClick={()=>void act("preview",true)}>按校正结果预览</Button></details>}
      {open && <form onSubmit={event => { event.preventDefault(); void act("send"); }}><textarea aria-label="新的任务要求" maxLength={4000} required disabled={busy} value={note} onChange={event => setNote(event.target.value)} placeholder="例如：先别实现，只给方案；预算控制在十分钟内；保留结果，换另一条路线。" /><div className="direction-submit"><small>当前安全执行节点结束后暂停；预览确认再继续。已有改动不会自动回滚。</small><Button type="submit" size="sm" icon={<Send />} disabled={busy || !note.trim()}>提交新要求</Button></div></form>}
      {error && <p role="alert" className="task-center-error">{error}</p>}
    </div>}
    {!!workspace.intents?.length && <details className="direction-history"><summary>方向调整记录 · {workspace.intents.length}</summary>{[...workspace.intents].reverse().map(item => <p key={item.id}>{item.note}<small>修订 {item.revision} · {item.status === "pending" ? "待处理" : item.status === "dismissed" ? "已撤回" : `已应用到修订 ${item.applied_revision}`}</small></p>)}</details>}
  </section>;
}
