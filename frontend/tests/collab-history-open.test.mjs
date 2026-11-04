import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const source=fileURLToPath(new URL("../src/hooks/useCollabV2.ts",import.meta.url));
const store=`export const state={}; for(const name of ['IsLoading','Error','Messages','SessionId','Status','Acceptance','Interrupted','PendingApprovals','Agents','UserRequest']) state['set'+name]=value=>state[name]=value; export const useCollabStore={getState:()=>state};`;
const api=`export class CollabV2WsClient {} export const calls=[]; export let live=false; export const setLive=value=>live=value; export const collabV2Api={getSession:async id=>{calls.push(['get',id]);if(!live)throw Error('missing');return {session_id:id,status:'running',user_request:'task',agents:[]}},restoreHistory:async id=>{calls.push(['restore',id]);return {session_id:id,status:'completed',user_request:'task',agents:[],task_acceptance:{status:'user_confirmed'}}}};`;
const result=await build({stdin:{contents:`export {openCollabHistory} from ${JSON.stringify(source)}; export {state} from 'mock-store'; export {calls,setLive} from 'mock-api';`,resolveDir:process.cwd()},bundle:true,write:false,platform:"node",format:"esm",plugins:[{name:"fixture",setup(b){b.onResolve({filter:/store\/collab|mock-store/},()=>({path:"store",namespace:"fixture"}));b.onResolve({filter:/lib\/collabV2Api|mock-api/},()=>({path:"api",namespace:"fixture"}));b.onLoad({filter:/.*/,namespace:"fixture"},args=>({contents:args.path==="store"?store:api,loader:"js"}));}}]});
const {openCollabHistory,state,calls,setLive}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));

test("opening a completed record after restart loads and restores its session state",async()=>{
  await openCollabHistory('completed');
  assert.deepEqual(calls.slice(-2),[['get','completed'],['restore','completed']]);
  assert.equal(state.SessionId,'completed');
  assert.equal(state.Status,'completed');
  assert.equal(state.Acceptance,'user_confirmed');
  assert.equal(state.IsLoading,false);
});

test("opening an active session does not restore or replace it",async()=>{
  setLive(true);
  await openCollabHistory('active');
  assert.deepEqual(calls.at(-1),['get','active']);
  assert.equal(state.SessionId,'active');
  assert.equal(state.Status,'running');
});
