import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

globalThis.localStorage = { getItem: () => null };
const bundle = await build({
  entryPoints: [fileURLToPath(new URL("../src/store/trace.ts", import.meta.url))],
  bundle: true, write: false, platform: "node", format: "esm",
  define: { "import.meta.env.VITE_API_BASE": '""' },
});
const { useTrace } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);
const event = (thread_id) => ({ thread_id, event: "node_end", node: "tool", step: 1, ts: "now" });
const response = (events) => new Response(JSON.stringify({ ok: true, data: { events } }));

test("an unchanged polling result keeps the existing snapshot and emits no updates", async () => {
  globalThis.fetch = async () => response([event("a")]);
  await useTrace.getState().loadForThread("a");
  const previous = useTrace.getState().events;
  let updates = 0;
  const unsubscribe = useTrace.subscribe(() => updates++);
  try {
    await useTrace.getState().stopPoll("a");
    assert.equal(useTrace.getState().events, previous);
    assert.equal(updates, 0);
  } finally { unsubscribe(); }
});

test("a late response cannot replace the newly selected conversation", async () => {
  let finishOld;
  globalThis.fetch = () => new Promise((resolve) => { finishOld = resolve; });
  const old = useTrace.getState().loadForThread("a");
  globalThis.fetch = async () => response([event("b")]);
  await useTrace.getState().loadForThread("b");
  finishOld(response([event("a")]));
  await old;
  assert.equal(useTrace.getState().activeThread, "b");
  assert.deepEqual(useTrace.getState().events, [event("b")]);
});

test("clearing the selection ends loading and rejects late SSE events", async () => {
  await useTrace.getState().loadForThread(null);
  useTrace.getState().ingestTrace([event("a")]);
  assert.equal(useTrace.getState().loading, false);
  assert.deepEqual(useTrace.getState().events, []);
});
