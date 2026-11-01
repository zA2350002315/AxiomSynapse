import {useConsole} from '../store/console';
import {useUi} from '../store/ui';

export function stageTaskRequest(text:string){
  useUi.getState().stageTaskGoal(text);
  const thread=useConsole.getState().active;
  if(thread)recordTaskRequest(thread,text);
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
