import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const result = await build({ entryPoints: [fileURLToPath(new URL("../src/lib/taskPlan.ts", import.meta.url))], bundle: true, write: false, platform: "node", format: "esm" });
const { planFromText, appendPlanStep, removePlanStep, cleanTaskPlan, withExperiment } = await import("data:text/javascript;base64," + Buffer.from(result.outputFiles[0].text).toString("base64"));

test("a goal without manual steps becomes one persistent task step", () => {
  const plan = planFromText("  make a report  ", "", "check sources\n\ncheck files");
  assert.equal(plan.goal, "make a report");
  assert.deepEqual(plan.steps, [{ id: "step-1", goal: "make a report", depends_on: [], outputs: [] }]);
  assert.deepEqual(plan.acceptance, ["check sources", "check files"]);
});

test("manual steps retain stable IDs and explicit dependencies", () => {
  const plan = planFromText("report", " read sources \n\n analyze \nwrite", "");
  assert.deepEqual(plan.steps.map(step => [step.id, step.depends_on]), [["step-1", []], ["step-2", ["step-1"]], ["step-3", ["step-2"]]]);
  assert.equal(plan.steps[1].goal, "analyze");
});

test("adding a branch preserves existing identities and does not rewire existing work", () => {
  const original = planFromText("report", "source\nreport", "");
  const branch = appendPlanStep(original, "branch", "step-1");
  assert.deepEqual(branch.steps.slice(0, 2), original.steps);
  assert.deepEqual(branch.steps[2].depends_on, ["step-1"]);
  assert.deepEqual(appendPlanStep(branch, "independent").steps[3].depends_on, []);
  assert.equal(original.steps.length, 2);
  assert.throws(() => appendPlanStep(branch, "branch"), /已存在/);
  assert.throws(() => appendPlanStep(branch, "new", "missing"), /不存在/);
});

test("removing a step cannot silently orphan downstream work or empty a plan", () => {
  const plan = planFromText("report", "source\nreport", "");
  assert.throws(() => removePlanStep(plan, "step-1"), /下游/);
  const remaining = removePlanStep(plan, "step-2");
  assert.deepEqual(remaining.steps.map(step => step.id), ["step-1"]);
  assert.throws(() => removePlanStep(remaining, "step-1"), /至少/);
});

test("preview rejects blank step requirements while trimming files and acceptance", () => {
  const plan = appendPlanStep(planFromText(" report ", "source", ""), "branch");
  assert.throws(() => cleanTaskPlan(plan), /每个步骤/);
  plan.steps[1].goal = " analyze "; plan.steps[1].outputs = [" report.md ", " "];
  plan.acceptance = [" verify ", " "];
  const clean = cleanTaskPlan(plan);
  assert.equal(clean.steps[1].goal, "analyze");
  assert.deepEqual(clean.steps[1].outputs, ["report.md"]);
  assert.deepEqual(clean.acceptance, ["verify"]);
  assert.equal(plan.steps[1].goal, " analyze ");
});

test("an optional experiment gates every root while preserving the existing graph", () => {
  const original={goal:"improve",acceptance:[],steps:[{id:"a",goal:"a",depends_on:[],outputs:[]},{id:"b",goal:"b",depends_on:[],outputs:[]},{id:"c",goal:"c",depends_on:["a","b"],outputs:[]}]};
  const settings={hypothesis:"reduce IO",scope:"small sample",metric:"ms",direction:"lower",minimum_improvement:5};
  const plan=withExperiment(original,settings,"probe");
  assert.deepEqual(plan.steps.map(step=>step.depends_on),[[],["probe"],["probe"],["a","b"]]);
  assert.equal(plan.experiment.step_id,"probe");
  assert.deepEqual(plan.steps[0].outputs,[plan.experiment.evidence_path]);
  assert.deepEqual(original.steps[0].depends_on,[]);
  assert.throws(()=>withExperiment(original,settings,"a"),/已存在/);
});
