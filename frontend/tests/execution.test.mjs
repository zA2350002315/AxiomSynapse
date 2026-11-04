import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";
import { createStore } from "zustand/vanilla";
import { subscribeWithSelector } from "zustand/middleware";
import { shallow } from "zustand/shallow";

const bundle = await build({
  entryPoints: [fileURLToPath(new URL("../src/lib/execution.ts", import.meta.url))],
  bundle: true, write: false, platform: "node", format: "esm",
});
const { currentExecution, executionContext, programOutcome, taskNoticeAction } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);

test("query structure checks do not claim business acceptance", () => {
  const outcome = programOutcome({ status: "verified", acceptance: { scope: "query_structure" } });
  assert.match(outcome.title, /结构/);
  assert.match(outcome.description, /仍需/);
});

test("execution progress uses only the current conversation and latest run", () => {
  const event = (thread_id, event, node, step) => ({ thread_id, event, node, step, ts: "now" });
  const summary = currentExecution([
    event("a", "run_start"), event("a", "node_end", "old", 1),
    event("b", "node_start", "other", 8), event("a", "run_start"),
    event("a", "node_start", "llm_node", 1), event("a", "node_end", "llm_node", 1),
    event("a", "node_start", "tool_node", 2),
  ], "a");
  assert.equal(summary.completed, 1);
  assert.equal(summary.current, "tool_node");
  assert.equal(summary.steps.length, 2);
  assert.equal(summary.failed, false);
});

test("tool failure is visible even when the node itself ended", () => {
  const summary = currentExecution([{ thread_id: "a", event: "node_end", node: "tool_node",
    step: 1, ts: "now", tool: { name: "write_file", ok: false } }], "a");
  assert.equal(summary.failed, true);
  assert.equal(summary.current, undefined);
});

test("an empty conversation has no invented progress", () => {
  assert.deepEqual(currentExecution([], "a"), { steps: [], completed: 0, current: undefined, failed: false });
});

test("a failed run ends the activity indicator even without node_end", () => {
  const summary = currentExecution([
    { thread_id: "a", event: "run_start", ts: "now" },
    { thread_id: "a", event: "node_start", node: "tool_node", step: 1, ts: "now" },
    { thread_id: "a", event: "run_end", error: "connection lost", ts: "now" },
  ], "a");
  assert.equal(summary.failed, true);
  assert.equal(summary.current, undefined);
  assert.equal(summary.completed, 0);
});

test("task context stays equal across streaming text updates but changes at task boundaries", () => {
  const state = { active: "a", busyThreads: new Set(["a"]), sessions: { a: { messages: [
    { id: "u1", role: "user", content: "generate a report" },
    { id: "a1", role: "assistant", content: "", streaming: true },
  ] } } };
  const store = createStore(subscribeWithSelector(() => state));
  let notifications = 0;
  const unsubscribe = store.subscribe(executionContext, () => notifications++, { equalityFn: shallow });
  for (let token = 0; token < 1000; token++) {
    const current = store.getState().sessions.a;
    store.setState({ sessions: { a: { ...current, messages: [current.messages[0],
      { ...current.messages[1], content: "x".repeat(token) }] } } });
  }
  assert.equal(notifications, 0);
  store.setState({ busyThreads: new Set() });
  assert.equal(notifications, 1);
  assert.equal(executionContext(store.getState()).task, "generate a report");
  const current = store.getState().sessions.a;
  store.setState({ sessions: { a: { messages: [...current.messages, { id: "u2", role: "user", content: "next task" }] } } });
  assert.equal(executionContext(store.getState()).task, "next task");
  assert.equal(executionContext(store.getState()).messageId, "u2");
  unsubscribe();
});

test("explicit invalidated program never claims a fallback ran", () => {
  assert.deepEqual(programOutcome({ status: "invalidated", fallback: false }), {
    title: "原程序已失效", description: "请检查失效原因后重新执行任务。",
  });
  assert.equal(programOutcome({ status: "invalidated", fallback: true }).title, "原程序失效，已改用普通执行");
  assert.equal(programOutcome({ status: "unknown" }).title, "程序状态待确认");
});

test("approval takes precedence over recovery when both are present", () => {
  assert.equal(taskNoticeAction(true, true), "approval");
  assert.equal(taskNoticeAction(false, true), "recover");
  assert.equal(taskNoticeAction(false, false), "chat");
});
