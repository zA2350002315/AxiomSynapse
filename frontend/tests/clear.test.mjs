import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";
import { setInterval as scheduleInterval } from "node:timers";

globalThis.setInterval = (...args) => { const timer = scheduleInterval(...args); timer.unref(); return timer; };

const storage = new Map();
globalThis.localStorage = {
  getItem: (key) => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, value),
  removeItem: (key) => storage.delete(key),
};
globalThis.window = {
  location: { protocol: "http:", host: "127.0.0.1", hash: "" },
  addEventListener() {},
  setTimeout(fn, delay) { const timer = setTimeout(fn, delay); timer.unref(); return timer; },
  clearTimeout,
};
globalThis.document = { title: "test", visibilityState: "visible" };
const respond = (data) => new Response(JSON.stringify({ ok: true, data }));
globalThis.fetch = async () => respond({ threads: {}, events: [] });
const bundle = await build({
  stdin: { contents: 'export { useConsole } from "./src/store/console";',
    resolveDir: fileURLToPath(new URL("..", import.meta.url)) },
  bundle: true, write: false, platform: "node", format: "esm",
  define: { "import.meta.env.VITE_API_BASE": '""' },
});
const { useConsole } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);
await new Promise(setImmediate);

test("clear waits for backend confirmation and retains messages on failure", async () => {
  const messages = [{ id: "old", role: "user", content: "keep this", ts: 1 }];
  useConsole.setState({ active: "thread", sessions: {
    thread: { id: "thread", title: "test", ts: 1, messages },
  } });
  const calls = [];
  let finishClear;
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return new Promise((resolve) => { finishClear = resolve; });
  };
  const clearing = useConsole.getState().clearThread();
  assert.deepEqual(useConsole.getState().sessions.thread.messages, messages);
  assert.equal(calls[0].url, "/api/clear");
  assert.deepEqual(JSON.parse(calls[0].options.body), { thread_id: "thread" });
  finishClear(new Response(JSON.stringify({ ok: false, error: "save failed" }), { status: 503 }));
  await clearing;
  assert.deepEqual(useConsole.getState().sessions.thread.messages, messages);
  assert.equal(calls.length, 1);

  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return respond({ cleared: true, events: [] });
  };
  await useConsole.getState().clearThread();
  assert.deepEqual(useConsole.getState().sessions.thread.messages, []);
  assert.ok(calls.every(({ url }) => url !== "/api/chat"));
});
