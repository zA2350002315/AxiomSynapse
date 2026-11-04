import {useConsole} from '../store/console';
import {useUi} from '../store/ui';
import {createWorkspaceTask,previewWorkspacePlan} from './taskWorkspace';

function taskThread() {
  if (!useConsole.getState().active) useConsole.getState().newSession();
  return useConsole.getState().active;
}

export async function startTaskRequest(text:string) {
  const thread=taskThread();
  if (!thread) throw new Error('无法创建会话，任务未启动');
  const messages=useConsole.getState().sessions[thread]?.messages || [];
  const previous=messages[messages.length-1];
  const goal=previous?.taskClarification ? `${previous.taskClarification}\n\n澄清问题：${previous.content}\n用户回答：${text}` : text;
  const result=await previewWorkspacePlan({goal,steps:[],acceptance:[],depth:'auto',smart:true});
  if (result.question) {
    useConsole.setState(state=>{
      const session=state.sessions[thread];
      if(!session)return state;
      return {sessions:{...state.sessions,[thread]:{...session,title:session.title === '新会话'?text.slice(0,24):session.title,ts:Date.now(),messages:[...session.messages,
        {id:crypto.randomUUID(),role:'user',content:text,ts:Date.now()},
        {id:crypto.randomUUID(),role:'assistant',content:result.question,taskClarification:goal,ts:Date.now()}]}}};
    });
    useConsole.getState().syncThread(thread);
    if(useConsole.getState().active===thread) useUi.setState({tasksOpen:true,taskFocusId:null});
    return;
  }
  const plan=result.plan;
  if (!plan) throw new Error('任务规划未返回有效结果');
  const {task}=await createWorkspaceTask(plan,thread);
  recordTaskRequest(thread,text);
  if(useConsole.getState().active===thread) useUi.setState({tasksOpen:true,taskFocusId:task.task_id});
}

// Persist the user's task request in the same conversation without starting a chat turn.
export function recordTaskRequest(threadId:string,text:string) {
  useConsole.setState(state=>{
    const session=state.sessions[threadId];
    if(!session)return state;
    return {sessions:{...state.sessions,[threadId]:{...session,
      title:session.title === '新会话'?text.slice(0,24):session.title,ts:Date.now(),
      messages:[...session.messages,{id:crypto.randomUUID(),role:'user',content:text,ts:Date.now()}]}}};
  });
  useConsole.getState().syncThread(threadId);
}
