import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";
const bundle = await build({ entryPoints:[fileURLToPath(new URL("../src/lib/taskDelivery.ts",import.meta.url))], bundle:true, write:false, platform:"node",format:"esm" });
const { deliveryState, finalResults } = await import("data:text/javascript;base64,"+Buffer.from(bundle.outputFiles[0].text).toString("base64"));

test("only the current completed revision can display accepted delivery", () => {
  const task = {status:"completed",metadata:{workspace:{revision:2,reviews:[{revision:1,status:"accepted"}]}}};
  assert.equal(deliveryState(task),"pending");
  task.metadata.workspace.reviews.push({revision:2,status:"accepted"});
  assert.equal(deliveryState(task),"accepted");
  task.status="running"; assert.equal(deliveryState(task),"pending");
  task.status="completed";task.metadata.workspace.reviews.push({revision:2,status:"changes_requested"});
  assert.equal(deliveryState(task),"changes_requested");
});

test("final replies come from completed leaf results rather than declaration order", () => {
  const task={metadata:{workspace:{plan:{steps:[{id:"report",depends_on:["facts"]},{id:"facts",depends_on:[]},{id:"review",depends_on:["facts"]}]},runs:{facts:{status:"completed"},report:{status:"completed"},review:{status:"failed"}}}}};
  assert.deepEqual(finalResults(task).map(step=>step.id),["report"]);
  task.metadata.workspace.runs.review.status="completed";
  assert.deepEqual(finalResults(task).map(step=>step.id),["report","review"]);
});
