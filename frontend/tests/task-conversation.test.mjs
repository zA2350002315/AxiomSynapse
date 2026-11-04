import assert from 'node:assert/strict';
import {test} from 'node:test';
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
const source=fileURLToPath(new URL('../src/lib/taskConversation.ts',import.meta.url));
const mock=`export let state={sessions:{a:{title:'新会话',messages:[],ts:0},b:{title:'other',messages:[],ts:0}}};export const synced=[];export const useConsole={setState:fn=>Object.assign(state,fn(state)),getState:()=>({...state,active:'a',syncThread:id=>synced.push(id)})};`;
const mockUi=`export const ui={};export const useUi={setState:value=>Object.assign(ui,value)};`;
const mockWorkspace=`export const calls=[];export let fail=false,question='';export const setFail=value=>fail=value;export const setQuestion=value=>question=value;export async function previewWorkspacePlan(body){calls.push(['plan',body]);if(fail)throw Error('规划失败');if(question)return {question};return {plan:{goal:body.goal}}}export async function createWorkspaceTask(plan,thread){calls.push(['create',plan,thread]);return {task:{task_id:'task-1'}}}`;
const result=await build({stdin:{contents:`export {recordTaskRequest,startTaskRequest} from ${JSON.stringify(source)};export {state,synced} from 'mock-console';export {ui} from 'mock-ui';export {calls,setFail,setQuestion} from 'mock-workspace';`,resolveDir:process.cwd()},bundle:true,write:false,platform:'node',format:'esm',plugins:[{name:'console-fixture',setup(build){build.onResolve({filter:/store\/console|mock-console/},()=>({path:'console',namespace:'fixture'}));build.onResolve({filter:/store\/ui|mock-ui/},()=>({path:'ui',namespace:'fixture'}));build.onResolve({filter:/taskWorkspace|mock-workspace/},()=>({path:'workspace',namespace:'fixture'}));build.onLoad({filter:/.*/,namespace:'fixture'},args=>({contents:args.path==='ui'?mockUi:args.path==='workspace'?mockWorkspace:mock,loader:'js'}));}}]});
const {recordTaskRequest,startTaskRequest,state,synced,ui,calls,setFail,setQuestion}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
test('task requests are saved in their conversation without touching another chat',()=>{
  const other=state.sessions.b;
  recordTaskRequest('a','review cache performance');
  assert.equal(state.sessions.a.messages.length,1);
  assert.equal(state.sessions.a.messages[0].role,'user');
  assert.equal(state.sessions.a.messages[0].content,'review cache performance');
  assert.ok(state.sessions.a.messages[0].id);
  assert.equal(state.sessions.a.title,'review cache performance');
  assert.equal(state.sessions.b,other);
  assert.deepEqual(synced,['a']);
});
test('later task directions preserve the conversation title and earlier requests',()=>{
  recordTaskRequest('a','only propose a plan');
  assert.equal(state.sessions.a.title,'review cache performance');
  assert.deepEqual(state.sessions.a.messages.map(item=>item.content),['review cache performance','only propose a plan']);
  assert.notEqual(state.sessions.a.messages[0].id,state.sessions.a.messages[1].id);
});
test('default task submission plans and creates the task in the current conversation',async()=>{
  await startTaskRequest('direct task');
  assert.equal(calls.at(-2)[0],'plan');
  assert.deepEqual(calls.at(-1),['create',{goal:'direct task'},'a']);
  assert.equal(state.sessions.a.messages.at(-1).content,'direct task');
  assert.equal(ui.taskFocusId,'task-1');
});
test('planning failure does not create a task or record a sent request',async()=>{
  const count=state.sessions.a.messages.length;
  setFail(true);
  await assert.rejects(startTaskRequest('failed task'),/规划失败/);
  assert.equal(state.sessions.a.messages.length,count);
  assert.equal(calls.at(-1)[0],'plan');
  setFail(false);
});
test('clarification is saved in the conversation and the answer continues the original goal',async()=>{
  setQuestion('Which scope?');
  await startTaskRequest('Research architecture');
  assert.deepEqual(state.sessions.a.messages.slice(-2).map(m=>[m.role,m.content]),[['user','Research architecture'],['assistant','Which scope?']]);
  assert.equal(state.sessions.a.messages.at(-1).taskClarification,'Research architecture');
  assert.equal(calls.at(-1)[0],'plan');
  setQuestion('');
  await startTaskRequest('Focus on Kubernetes');
  assert.match(calls.at(-2)[1].goal,/Research architecture[\s\S]*Which scope\?[\s\S]*Focus on Kubernetes/);
  assert.equal(calls.at(-1)[0],'create');
  assert.equal(state.sessions.a.messages.at(-1).content,'Focus on Kubernetes');
});
