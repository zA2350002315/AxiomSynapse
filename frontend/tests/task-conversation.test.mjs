import assert from 'node:assert/strict';
import {test} from 'node:test';
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
const source=fileURLToPath(new URL('../src/lib/taskConversation.ts',import.meta.url));
const mock=`export let state={sessions:{a:{title:'新会话',messages:[],ts:0},b:{title:'other',messages:[],ts:0}}};export const synced=[];export const useConsole={setState:fn=>Object.assign(state,fn(state)),getState:()=>({...state,active:'a',syncThread:id=>synced.push(id)})};`;
const mockUi=`export const staged=[];export const useUi={getState:()=>({stageTaskGoal:text=>staged.push(text)})};`;
const result=await build({stdin:{contents:`export {recordTaskRequest,stageTaskRequest} from ${JSON.stringify(source)};export {state,synced} from 'mock-console';export {staged} from 'mock-ui';`,resolveDir:process.cwd()},bundle:true,write:false,platform:'node',format:'esm',plugins:[{name:'console-fixture',setup(build){build.onResolve({filter:/store\/console|mock-console/},()=>({path:'console',namespace:'fixture'}));build.onResolve({filter:/store\/ui|mock-ui/},()=>({path:'ui',namespace:'fixture'}));build.onLoad({filter:/.*/,namespace:'fixture'},args=>({contents:args.path==='ui'?mockUi:mock,loader:'js'}));}}]});
const {recordTaskRequest,stageTaskRequest,state,synced,staged}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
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
test('staging a task immediately records the user request in the same message stream',()=>{
  stageTaskRequest('new task goal');
  assert.deepEqual(staged,['new task goal']);
  assert.equal(state.sessions.a.messages.at(-1).content,'new task goal');
});
