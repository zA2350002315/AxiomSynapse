import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";
const bundle = await build({ entryPoints: [fileURLToPath(new URL("../src/lib/taskMap.ts", import.meta.url))], bundle:true, write:false, platform:"node", format:"esm" });
const { taskLayers, downstreamOf, taskInsight } = await import("data:text/javascript;base64," + Buffer.from(bundle.outputFiles[0].text).toString("base64"));
const plan = { goal:"report", acceptance:[], steps:[
  {id:"report",goal:"report",depends_on:["research","draft"],outputs:[]},
  {id:"research",goal:"research",depends_on:["source"],outputs:[]},
  {id:"source",goal:"source",depends_on:[],outputs:[]},
  {id:"draft",goal:"draft",depends_on:["source"],outputs:[]},
]};

test("map layers follow dependencies instead of declaration order and align forks", () => {
  assert.deepEqual(taskLayers(plan).map(layer => layer.map(step => step.id)), [["source"],["research","draft"],["report"]]);
  assert.deepEqual([...downstreamOf(plan,"research")].sort(), ["report","research"]);
  assert.equal(downstreamOf(plan,"research").has("draft"),false);
});

test("cycle and missing dependencies cannot become misleading map layouts", () => {
  assert.throws(() => taskLayers({...plan,steps:[{id:"a",depends_on:["b"]},{id:"b",depends_on:["a"]}]}));
  assert.throws(() => taskLayers({...plan,steps:[{id:"a",depends_on:["missing"]}]}));
});

test("next action follows approvals and pause state and never claims acceptance", () => {
  const task = {status:"paused",pause_reason:"human_approval",metadata:{workspace:{runs:{},plan,revision:1}}};
  assert.match(taskInsight(task),/审批/);
  task.status="running";task.pause_reason=null;task.metadata.workspace.pause_requested=true;
  assert.match(taskInsight(task),/暂停请求/);
  task.status="completed";task.metadata.workspace.runs={a:{artifacts:{"report.md":"hash"}}};
  assert.match(taskInsight(task),/1 份交付物/);
  assert.match(taskInsight(task),/检查/);
});

test("pending direction and proposal-only completion are surfaced without claiming implementation", () => {
  const task={status:"running",metadata:{workspace:{intents:[{status:"pending"}],runs:{},plan:{policy:{delivery_mode:"plan_only"}}}}};
  assert.match(taskInsight(task),/当前安全执行节点结束后暂停/);
  task.status="completed"; task.metadata.workspace.intents=[];
  assert.match(taskInsight(task),/未实施后续改动/);
});
