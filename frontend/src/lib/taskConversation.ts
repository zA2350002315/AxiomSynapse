import {useConsole} from '../store/console';
import {useUi} from '../store/ui';
import {createWorkspaceTask,previewWorkspacePlan} from './taskWorkspace';

function taskThread() {
  if (!useConsole.getState().active) useConsole.getState().newSession();
  return useConsole.getState().active;
}

export function stageTaskRequest(text:string){
  const thread=taskThread();
  useUi.getState().stageTaskGoal(text);
  if(thread)recordTaskRequest(thread,text);
}

export async function startTaskRequest(text:string) {
  const thread=taskThread();
  if (!thread) throw new Error('无法创建会话，任务未启动');
  const {plan}=await previewWorkspacePlan({goal:text,steps:[],acceptance:[],depth:'auto',smart:true});
  const {task}=await createWorkspaceTask(plan,thread);
  recordTaskRequest(thread,text);
  if(useConsole.getState().active===thread) useUi.setState({taskFocusId:task.task_id});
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
