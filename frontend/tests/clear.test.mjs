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
  setInterval: globalThis.setInterval,
  setTimeout(fn, delay) { const timer = setTimeout(fn, delay); timer.unref(); return timer; },
  clearTimeout,
};
globalThis.document = { title: "test", visibilityState: "visible" };
const respond = (data) => new Response(JSON.stringify({ ok: true, data }));
globalThis.fetch = async () => respond({ threads: {}, events: [] });
const bundle = await build({
  stdin: { contents: 'export { useConsole } from "./src/store/console"; export { useUi } from "./src/store/ui"; export { runTurn } from "./src/lib/sse";',
    resolveDir: fileURLToPath(new URL("..", import.meta.url)) },
  bundle: true, write: false, platform: "node", format: "esm",
  define: { "import.meta.env.VITE_API_BASE": '""' },
});
const { useConsole, useUi, runTurn } = await import(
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

test("approval stays available after a lost response and the retry sends the same ID", async () => {
  const first = {
    id: "approval-message", role: "assistant", content: "", pending: true,
    approval_id: "first", tool_call: { action: "write" },
  };
  useConsole.setState((state) => ({
    active: "approval",
    sessions: { approval: { title: "approval", ts: 1, messages: [first] } },
    settings: { ...state.settings, model: "fixture" },
  }));
  const attempts = [];
  globalThis.fetch = async (url, options) => {
    if (url === "/api/resume") {
      attempts.push(JSON.parse(options.body));
      if (attempts.length === 1) throw new TypeError("Failed to fetch");
      return respond({ pending: true, approval_id: "second", tool_call: { action: "next" } });
    }
    return respond({ events: [], status: "saved" });
  };

  const submit = () => useConsole.getState().resume("approve", "looks good", first.id);
  await submit();
  assert.deepEqual(useConsole.getState().sessions.approval.messages, [first]);
  assert.equal(useConsole.getState().busyThreads.has("approval"), false);
  await submit();
  assert.deepEqual(attempts.map(({ approval_id }) => approval_id), ["first", "first"]);
  const messages = useConsole.getState().sessions.approval.messages;
  assert.equal(messages.length, 1);
  assert.equal(messages[0].approval_id, "second");
});

test("a streamed pending event preserves the approval ID", async () => {
  globalThis.fetch = async () => new Response(
    'data: {"type":"pending","approval_id":"current","tool_call":{"action":"write"}}\n\n',
    { headers: { "Content-Type": "text/event-stream" } },
  );
  const result = await runTurn("/api/chat", {});
  assert.equal(result.kind, "pending");
  assert.equal(result.approval_id, "current");
});

test("the server deletion takes precedence over cached and unsynced content", async () => {
  storage.set("synapse_console_sync_v1", JSON.stringify({ pending: ["removed", "offline"], tombstones: [] }));
  const cached = { title: "test", ts: 1, messages: [{ id: "u", role: "user", content: "cached" }] };
  useConsole.setState({ active: "removed", sessions: { removed: cached, offline: cached } });
  const uploaded = [];
  globalThis.fetch = async (url, options) => {
    if (options?.method === "POST") uploaded.push(JSON.parse(options.body).id);
    return respond({ threads: {}, deleted_ids: ["removed"], status: "saved" });
  };
  await useConsole.getState().hydrate();
  assert.equal(useConsole.getState().sessions.removed, undefined);
  assert.equal(useConsole.getState().active, "offline");
  assert.deepEqual(uploaded, ["offline"]);
});

test("undo restores the same conversation with the token from the confirmed delete", async () => {
  const original = { title: "test", ts: 1, messages: [{ id: "u", role: "user", content: "keep" }] };
  useConsole.setState({ active: "undo", sessions: { undo: original } });
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push([url, options]);
    return options?.method === "DELETE" ? respond({ restore_token: "token" }) : respond({ status: "saved" });
  };
  useConsole.getState().delSession("undo");
  assert.equal(useConsole.getState().sessions.undo, undefined);
  await new Promise(setImmediate);
  await useUi.getState().toastMsg.actionCb();
  assert.equal(calls[0][0], "/api/sessions/undo");
  assert.equal(calls[1][0], "/api/sessions");
  assert.equal(JSON.parse(calls[1][1].body).restore_token, "token");
  assert.deepEqual(useConsole.getState().sessions.undo.messages, original.messages);
});

test("session sync retries after 2, 4 and 8 seconds and stops", async () => {
  useConsole.setState({ active: "retry", sessions: { retry: { title: "retry", ts: 1, messages: [] } } });
  const previousSetTimeout = window.setTimeout;
  const timers = [];
  window.setTimeout = (callback, delay) => {
    if (delay < 2000) return previousSetTimeout(callback, delay);
    timers.push({ callback, delay });
    return 1000000 + timers.length;
  };
  let requests = 0;
  globalThis.fetch = async () => {
    requests++;
    return new Response(JSON.stringify({ ok: false, error: "unavailable" }), { status: 503 });
  };
  try {
    useConsole.getState().syncThread("retry");
    for (const delay of [2000, 4000, 8000]) {
      await new Promise(setImmediate);
      assert.equal(timers.length, 1);
      assert.equal(timers[0].delay, delay);
      timers.shift().callback();
    }
    await new Promise(setImmediate);
    assert.equal(requests, 4);
    assert.deepEqual(timers, []);
  } finally {
    window.setTimeout = previousSetTimeout;
  }
});
