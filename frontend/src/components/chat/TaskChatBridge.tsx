import {useEffect,useRef,useState} from 'react';
import {useConsole} from '../../store/console';
import {useUi} from '../../store/ui';
import Markdown from '../Markdown';
import {Button} from '../ui';
import {Check,Loader2,Play,Pause,FileText} from '../../lib/icons';
import {TaskPlanningOptions,defaultPlanning} from '../settings/TaskPlanningOptions';
import {TaskPlanEditor} from '../settings/TaskPlanEditor';
import {ExperimentFields} from '../settings/TaskExperiment';
import {withExperiment} from '../../lib/taskPlan';
import {BudgetFields} from '../settings/TaskBudget';
import {listWorkspaceTasks,createWorkspaceTask,previewWorkspacePlan,previewTaskIntents,previewTaskRoute,refreshTaskRoutes,
  workspaceAction,previewRevision,inspectTaskArtifact,inspectTaskSource,submitDeliveryReview,previewDeliveryFeedback,
  type TaskPlan,type WorkspaceTask,type SteeringDraft,type BudgetLimits,type TaskArtifactPreview,type IntentInterpretation} from '../../lib/taskWorkspace';
import {taskInsight} from '../../lib/taskMap';
import {taskResultSteps} from '../../lib/taskMessages';
import '../../styles/task-messages.css';
import '../../styles/task-center.css';

// Tasks share the message stream and composer. There is no workspace shell or task panel.
export function TaskChatBridge(){
  const thread=useConsole(s=>s.active),goal=useUi(s=>s.taskGoal);
  const [tasks,setTasks]=useState<WorkspaceTask[]>([]),[error,setError]=useState('');
  const [plan,setPlan]=useState<TaskPlan|null>(null),[planning,setPlanning]=useState(defaultPlanning),[busy,setBusy]=useState(false);
  const [experimentEnabled,setExperimentEnabled]=useState(false),[experiment,setExperiment]=useState({hypothesis:'',scope:'',metric:'',direction:'lower' as 'lower'|'higher',minimum_improvement:5});
  const request=useRef(0);
  const refresh=async()=>{if(thread){const result=await listWorkspaceTasks(thread);if(useConsole.getState().active===thread)setTasks(result.tasks.filter(task=>task.metadata.workspace));}};
  useEffect(()=>{
    if(!thread)return;
    let live=true,checking=false;
    const poll=async()=>{if(checking)return;checking=true;try{const result=await listWorkspaceTasks(thread);if(live){setTasks(result.tasks.filter(task=>task.metadata.workspace));setError('');}}catch(reason){if(live)setError(String(reason instanceof Error?reason.message:reason));}finally{checking=false;}};
    void poll();const timer=setInterval(()=>void poll(),2000);
    return()=>{live=false;clearInterval(timer);};
  },[thread]);
  useEffect(()=>{request.current++;setPlan(null);setError('');},[goal,planning,experimentEnabled,experiment]);
  const build=async()=>{
    const result=await previewWorkspacePlan({goal,steps:[],acceptance:[],depth:planning.depth,smart:planning.smart,budget:planning.budget,
      route_a:planning.compare?planning.route_a:'',route_b:planning.compare?planning.route_b:'',criteria:planning.criteria,dimensions:planning.dimensions});
    return experimentEnabled?withExperiment(result.plan,experiment,`probe-${crypto.randomUUID()}`):result.plan;
  };
  const prepare=async()=>{const version=request.current;setBusy(true);setError('');try{const value=await build();if(version===request.current)setPlan(value);}catch(reason){setError(reason instanceof Error?reason.message:String(reason));}finally{setBusy(false);}};
  const start=async()=>{
    const version=request.current;setBusy(true);setError('');
    try{const value=plan || await build();if(version!==request.current)return;
      const result=await createWorkspaceTask(value,thread || undefined);
      if(useConsole.getState().active===thread){useUi.setState({taskGoal:'',taskFocusId:result.task.task_id});setPlan(null);await refresh();}
    }catch(reason){setError(reason instanceof Error?reason.message:String(reason));}finally{setBusy(false);}
  };
  if(!goal && !tasks.length)return null;
  return <div className="task-message-stream" aria-label="任务消息">
    {tasks.slice().reverse().map(task=><TaskMessages key={task.task_id} task={task} refresh={refresh}/>)}
    {goal && <article className="task-message" aria-label="任务执行安排"><span className="task-message-byline">小 E · 执行安排</span>
      <p>我会围绕「{goal}」推进，执行结果会接在这段对话里。</p>
      {plan && <><ol className="task-message-plan">{plan.steps.map(step=><li key={step.id}>{step.goal}<small>{step.mode==='inspect'?'只读检查':step.mode==='ask'?'文字方案':'执行与验证'}</small></li>)}</ol><p className="task-message-muted">{plan.policy?.reason}</p></>}
      <details><summary>调整执行方式</summary><TaskPlanningOptions value={planning} onChange={setPlanning} disabled={busy} manual={false} preview={null}/><label><input type="checkbox" disabled={busy} checked={experimentEnabled} onChange={event=>setExperimentEnabled(event.target.checked)}/>先验证关键假设</label>{experimentEnabled && <ExperimentFields value={experiment} onChange={setExperiment} disabled={busy}/>}</details>
      {plan && <details><summary>微调步骤与验收要求</summary><TaskPlanEditor plan={plan} disabled={busy} onChange={setPlan}/></details>}
      <div className="task-message-actions"><Button size="sm" variant="primary" disabled={busy} icon={<Play/>} onClick={()=>void start()}>{busy?'正在准备…':'开始执行'}</Button><Button size="sm" variant="ghost" disabled={busy} onClick={()=>void prepare()}>先看计划</Button><Button size="sm" variant="ghost" disabled={busy} onClick={()=>useUi.setState({taskGoal:''})}>取消</Button></div>
    </article>}
    {error && <p className="task-message-error" role="alert">{error}</p>}
  </div>;
}

function TaskMessages({task,refresh}:{task:WorkspaceTask;refresh:()=>Promise<void>}){
  const workspace=task.metadata.workspace!,active=['pending','running'].includes(task.status);
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[draft,setDraft]=useState<SteeringDraft|null>(null);
  const [preview,setPreview]=useState<TaskArtifactPreview|null>(null),[limits,setLimits]=useState<BudgetLimits>({});
  const [draftChecked,setDraftChecked]=useState(true),[feedback,setFeedback]=useState(''),[feedbackId,setFeedbackId]=useState<string>();
  const [correction,setCorrection]=useState<IntentInterpretation['kind']>('guidance');
  useEffect(()=>{setLimits(workspace.plan.policy || {});setPreview(null);setDraft(null);},[workspace.revision]);
  const action=async(operation:()=>Promise<unknown>)=>{setBusy(true);setError('');try{await operation();await refresh();}catch(reason){setError(reason instanceof Error?reason.message:String(reason));}finally{setBusy(false);}};
  const acceptDraft=(value:SteeringDraft)=>{if(value.requires_clarification){setError(value.question || '请在输入框补充要求');return;}setDraft(value);setDraftChecked(true);setFeedbackId(undefined);};
  const apply=()=>action(async()=>{if(!draft)return;
    if(draft.control_action==='budget')await workspaceAction(task.task_id,'budget',{revision:draft.revision,limits:draft.limits,intent_ids:draft.intent_ids});
    else await workspaceAction(task.task_id,'revise',{revision:draft.revision,plan:draft.plan,intent_ids:draft.intent_ids,feedback_id:feedbackId});
    setDraft(null);await workspaceAction(task.task_id,'resume');
  });
  const pending=(workspace.intents || []).filter(item=>item.status==='pending');
  const results=taskResultSteps(workspace.plan,workspace.runs);
  const files=workspace.plan.steps.flatMap(step=>Object.keys(workspace.runs[step.id]?.artifacts || {}).map(path=>({step:step.id,path})));
  const spec=workspace.plan.comparison;
  const probe=workspace.plan.experiment,measurement=probe?workspace.runs[probe.step_id]?.experiment:null;
  return <article className="task-message" aria-label={`任务：${task.name}`}>
    <span className="task-message-byline">小 E · {task.name}</span>
    <div className="task-message-progress">{active?<Loader2 size={13} className="task-message-spinner"/>:task.status==='completed'?<Check size={13}/>:null}<span>{active?'正在执行':task.status==='completed'?'执行完成':task.status==='paused'?'已暂停':'需要检查'} · {task.current_step}/{task.total_steps} 步</span>
      <details><summary>过程</summary><ol>{workspace.plan.steps.map(step=><li key={step.id}><span>{step.goal}</span><small>{workspace.runs[step.id]?.status==='completed'?'已完成':workspace.runs[step.id]?.status==='running'?'进行中':workspace.runs[step.id]?.status==='failed'?'失败':'待执行'}</small>{workspace.runs[step.id]?.error && <p>{workspace.runs[step.id].error}</p>}</li>)}</ol></details></div>
    {(task.status!=='completed' || pending.length>0) && <p className="task-message-muted">{taskInsight(task)}</p>}
    {probe && <details><summary>前置实验 · {measurement?.status==='passed'?'达到门槛':measurement?'需检查':'待验证'}</summary><p>{probe.hypothesis}</p><p>{probe.metric}：基线 {measurement?.baseline ?? '—'} · 候选 {measurement?.candidate ?? '—'} · 提升 {measurement?.improvement ?? '—'}%</p><p className="task-message-muted">{measurement?.reason} {measurement?.method} · 数值来自执行记录，尚未独立复测。</p></details>}
    {results.map(step=><div className="task-message-result" key={step.id}><Markdown text={workspace.runs[step.id].assessment?.summary || workspace.runs[step.id].reply || ''}/><details><summary>提出修改意见</summary><textarea aria-label={`对${step.goal}的修改意见`} value={feedback} disabled={busy} onChange={event=>setFeedback(event.target.value)}/><Button size="sm" variant="ghost" disabled={busy || active || !!pending.length || !feedback.trim()} onClick={()=>void action(async()=>{const value=await previewDeliveryFeedback(task.task_id,{revision:workspace.revision,note:feedback,step_id:step.id});acceptDraft(value);setFeedbackId(value.review.id);})}>预览修改</Button></details></div>)}
    {spec && <details><summary>候选路线与取舍</summary>{spec.route_ids.map(id=><div className="task-message-route" key={id}><strong>{workspace.plan.steps.find(step=>step.id===id)?.goal}</strong><Markdown text={workspace.runs[id]?.assessment?.summary || workspace.runs[id]?.reply || '正在评估…'}/>{workspace.runs[id]?.assessment && <p className="task-message-muted">{spec.dimensions?.map(item=>`${item.label}：${workspace.runs[id].assessment?.scores[item.id] ?? '待验证'}`).join(' · ')}（模型估计）</p>}<Button size="sm" variant="ghost" disabled={busy || active || !!pending.length || [...spec.route_ids,spec.summary_id].some(key=>workspace.runs[key]?.status!=='completed')} onClick={()=>void action(async()=>acceptDraft(await previewTaskRoute(task.task_id,id)))}>采用这条路线</Button></div>)}<Button size="sm" variant="ghost" disabled={busy || active || !!pending.length} onClick={()=>void action(async()=>acceptDraft(await refreshTaskRoutes(task.task_id)))}>重新评估</Button></details>}
    {!!files.length && <div className="task-message-files">{files.map(file=><button key={`${file.step}:${file.path}`} disabled={busy} onClick={()=>void action(async()=>setPreview(await inspectTaskArtifact(task.task_id,file.step,file.path)))}><FileText size={13}/>{file.path}</button>)}</div>}
    {preview && <details open className="task-message-file"><summary>{preview.path}</summary><pre>{preview.kind==='text'?preview.text:'二进制文件'}{preview.truncated?'\n…已截断':''}</pre><button onClick={()=>setPreview(null)}>关闭预览</button></details>}
    {!!pending.length && <><p className="task-message-muted">已收到新的要求，审阅调整后继续。</p><div className="task-message-actions"><Button size="sm" disabled={busy || active} onClick={()=>void action(async()=>acceptDraft(await previewTaskIntents(task.task_id)))}>预览调整</Button><Button size="sm" variant="ghost" disabled={busy} onClick={()=>void action(()=>workspaceAction(task.task_id,'dismiss-intents',{revision:workspace.revision}))}>撤回要求</Button></div></>}
    {!!pending.length && <details><summary>校正理解结果</summary><select aria-label="调整类型" disabled={busy} value={correction} onChange={event=>setCorrection(event.target.value as IntentInterpretation['kind'])}><option value="guidance">补充要求</option><option value="plan_only">只给方案</option><option value="implement">开始实施</option><option value="depth">深入检查</option></select><Button size="sm" variant="ghost" disabled={busy || active} onClick={()=>void action(async()=>acceptDraft(await previewTaskIntents(task.task_id,{kind:correction,...(correction==='depth'?{depth:'thorough' as const}:{})})))}>按此理解预览</Button></details>}
    {draft && <div className="task-message-revision"><p>{draft.interpretation || '调整后继续执行。'}</p><p className="task-message-muted">{draftChecked?`保留 ${draft.reused.length} 步 · 执行 ${draft.invalidated.length} 步`:'步骤已修改，请重新预览影响。'}</p>{draft.control_action!=='budget' && <details><summary>检查与修改步骤</summary><TaskPlanEditor plan={draft.plan} disabled={busy} onChange={plan=>{setDraft({...draft,plan});setDraftChecked(false);}}/></details>}<div className="task-message-actions">{!draftChecked && <Button size="sm" disabled={busy} onClick={()=>void action(async()=>{setDraft({...draft,...await previewRevision(task.task_id,draft.plan)});setDraftChecked(true);})}>预览影响</Button>}<Button size="sm" disabled={busy || !draftChecked} onClick={()=>void apply()}>确认并继续</Button><Button size="sm" variant="ghost" disabled={busy} onClick={()=>setDraft(null)}>取消调整</Button></div></div>}
    {task.pause_reason==='human_approval' && <><p>工具操作需要确认，请核对后决定是否继续。</p><details><summary>查看待审批操作</summary><pre>{JSON.stringify(Object.values(workspace.runs).find(run=>run.status==='paused'),null,2)}</pre></details><div className="task-message-actions">{['approve','reject'].map(decision=><Button key={decision} size="sm" disabled={busy || !!pending.length} onClick={()=>void action(()=>workspaceAction(task.task_id,'resume',{decision}))}>{decision==='approve'?'批准并继续':'拒绝'}</Button>)}</div></>}
    {task.status==='paused' && <details><summary>调整预算</summary><BudgetFields value={limits} onChange={setLimits} disabled={busy}/><p className="task-message-muted">在安全节点检查，正在执行的工具不会被强制中断。</p><Button size="sm" disabled={busy || !!pending.length} onClick={()=>void action(async()=>{const values={boundary_budget_s:limits.boundary_budget_s ?? null,max_graph_nodes:limits.max_graph_nodes ?? null,max_tool_requests:limits.max_tool_requests ?? null,max_total_tokens:limits.max_total_tokens ?? null};await workspaceAction(task.task_id,'budget',{revision:workspace.revision,limits:values});await workspaceAction(task.task_id,'resume');})}>更新预算并继续</Button></details>}
    <div className="task-message-actions">{active?<><Button size="sm" variant="ghost" icon={<Pause/>} disabled={busy} onClick={()=>void action(()=>workspaceAction(task.task_id,'pause'))}>暂停</Button><Button size="sm" variant="ghost" disabled={busy} onClick={()=>void action(()=>workspaceAction(task.task_id,'cancel'))}>停止</Button></>:<>{['paused','failed'].includes(task.status) && !['human_approval','experiment_gate','resource_limit','budget_limit'].includes(task.pause_reason || '') && <Button size="sm" variant="ghost" disabled={busy || !!pending.length} onClick={()=>void action(()=>workspaceAction(task.task_id,'resume'))}>继续</Button>}{task.status==='completed' && <Button size="sm" variant="ghost" disabled={busy || !!pending.length || workspace.reviews?.some(review=>review.revision===workspace.revision && review.status==='accepted')} onClick={()=>void action(()=>submitDeliveryReview(task.task_id,{revision:workspace.revision,status:'accepted',note:'在主会话中确认交付'}))}>{workspace.reviews?.some(review=>review.revision===workspace.revision && review.status==='accepted')?'已确认交付':'确认交付'}</Button>}</>}{<Button size="sm" variant="ghost" onClick={()=>useUi.getState().openTasks(task.task_id)}>继续这个任务</Button>}</div>
    <details><summary>更多执行设置</summary><Button size="sm" variant="ghost" onClick={()=>useUi.setState({tasksOpen:true,taskFocusId:null})}>下一条作为新目标</Button>{!active && !pending.length && <Button size="sm" variant="ghost" disabled={busy} onClick={()=>void action(async()=>acceptDraft({plan:workspace.plan,...await previewRevision(task.task_id,workspace.plan)}))}>调整步骤与验收要求</Button>}{spec?.route_ids.map(id=><div key={id}>{workspace.runs[id]?.assessment?.references.map(ref=><button className="task-message-source" key={ref.path} disabled={busy} onClick={()=>void action(async()=>setPreview(await inspectTaskSource(task.task_id,ref.step_id,ref.path)))}>{ref.path} · {ref.sha256.slice(0,8)}</button>)}</div>)}</details>
    {error && <p className="task-message-error" role="alert">{error}</p>}
  </article>;
}
