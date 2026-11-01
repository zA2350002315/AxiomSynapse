import assert from 'node:assert/strict';
import {test} from 'node:test';
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';
const result=await build({entryPoints:[fileURLToPath(new URL('../src/lib/taskMessages.ts',import.meta.url))],bundle:true,write:false,platform:'node',format:'esm'});
const {taskResultSteps}=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].text).toString('base64'));
const plan={steps:[{id:'source',depends_on:[]},{id:'a',depends_on:['source']},{id:'b',depends_on:['source']}]};
test('message results show completed terminal branches without repeating source replies',()=>{
  const runs={source:{status:'completed'},a:{status:'completed'},b:{status:'running'}};
  assert.deepEqual(taskResultSteps(plan,runs).map(step=>step.id),['a']);
  runs.b.status='completed';assert.deepEqual(taskResultSteps(plan,runs).map(step=>step.id),['a','b']);
});
test('unfinished results never appear as completed answers',()=>{
  assert.deepEqual(taskResultSteps(plan,{source:{status:'completed'},a:{status:'paused'},b:{status:'failed'}}),[]);
});
