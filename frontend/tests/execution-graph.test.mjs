import assert from 'node:assert/strict';
import {test} from 'node:test';
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
const result=await build({entryPoints:[fileURLToPath(new URL('../src/lib/executionGraph.ts',import.meta.url))],bundle:true,write:false,platform:'node',format:'esm'});
const {executionNodes}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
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
