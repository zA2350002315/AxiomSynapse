import assert from 'node:assert/strict';
import {test} from 'node:test';
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
const result=await build({entryPoints:[fileURLToPath(new URL('../src/lib/executionGraph.ts',import.meta.url))],bundle:true,write:false,platform:'node',format:'esm'});
const {executionNodes,compactTurnTrace,executionTurnNodes}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
const event=(name,node='llm',step=1,thread_id='a',ts='2026-10-31T10:00:00Z')=>({event:name,node,step,thread_id,ts});
test('graph isolates conversation and latest execution and merges node completion',()=>{
 const nodes=executionNodes([event('node_end','old'),event('run_start'),event('node_start','llm',0),event('node_end','llm',1),event('node_start','llm',0),event('node_start','tools',2,'b')],'a');
 assert.equal(nodes.length,1);assert.equal(nodes[0].event.event,'node_end');assert.equal(nodes[0].event.node,'llm');
});
test('graph preserves repeated visits by step and excludes stale previous-turn events',()=>{
 assert.equal(executionNodes([event('node_end','llm',1),event('node_start','llm',2)],'a').length,2);
 assert.equal(executionNodes([event('node_end')],'a',Date.parse('2026-10-31T10:02:00Z')).length,0);
});

test('real tracer steps pair across the increment and preserve repeat visits',()=>{
 const nodes=executionNodes([event('run_start'),event('node_start','llm_node',0),event('node_end','llm_node',1),event('node_start','tool_node',1),event('node_end','tool_node',2),event('node_start','llm_node',2)],'a');
 assert.equal(nodes.length,3);
 assert.deepEqual(nodes.map(n=>n.event.event),['node_end','node_end','node_start']);
});

test('saved turn trace preserves actual node and tool outcomes without model or argument payloads',()=>{
 const events=[event('run_start'),{...event('node_end','tool_node',1),input:'private model input',tool:{name:'read_file',ok:true,args:{secret:'private'},calls:[{name:'read_file',ok:true,result_preview:'file content'}]}},event('node_start','tool_node',0,'other')];
 const saved=compactTurnTrace(events,'a');
 assert.equal(saved.length,2);
 assert.equal(saved[1].tool.calls[0].result_preview,'file content');
 assert.equal(saved[1].input,undefined);
 assert.equal(saved[1].tool.args,undefined);
 assert.deepEqual(executionNodes(saved,'a').map(n=>n.event.node),['tool_node']);
});

test('a turn shows successive graph runs without merging their visits',()=>{
 const events=[event('run_start'),event('node_start','llm_node',0),event('node_end','llm_node',1),event('run_end'),event('run_start'),event('node_start','llm_node',0)];
 const nodes=executionTurnNodes(events,'a');
 assert.equal(nodes.length,2);
 assert.notEqual(nodes[0].id,nodes[1].id);
});

test('streamed events remain usable after serializing the message history', async()=>{
 const sse=await build({entryPoints:[fileURLToPath(new URL('../src/lib/sse.ts',import.meta.url))],bundle:true,write:false,platform:'node',format:'esm'});
 const {runTurn}=await import('data:text/javascript;base64,'+Buffer.from(sse.outputFiles[0].text).toString('base64'));
 const originalFetch=globalThis.fetch;
 const trace=[event('run_start'),event('node_start','tool_node',0),{...event('node_end','tool_node',1),tool:{name:'read_file',ok:true,calls:[{name:'read_file',ok:true,result_preview:'结果'}]}}];
 const frames=[{type:'trace',events:trace},{type:'token',content:'回答'},{type:'done',reply:'回答'}];
 try {
  globalThis.fetch=async()=>new Response(frames.map(frame=>`data: ${JSON.stringify(frame)}\n\n`).join(''),{headers:{'Content-Type':'text/event-stream'}});
  const collected=[];
  const result=await runTurn('/api/chat',{}, {onTrace: batch=>collected.push(...compactTurnTrace(batch,'a'))});
  const restored=JSON.parse(JSON.stringify({role:'assistant',content:result.reply,execution_trace:collected}));
  const nodes=executionTurnNodes(restored.execution_trace,'a');
  assert.equal(restored.content,'回答');
  assert.equal(nodes.length,1);
  assert.equal(nodes[0].event.tool.calls[0].result_preview,'结果');
 } finally { globalThis.fetch=originalFetch; }
});
