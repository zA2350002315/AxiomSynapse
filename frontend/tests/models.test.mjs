import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

globalThis.localStorage = { getItem: () => null };
const bundle = await build({
  entryPoints: [fileURLToPath(new URL("../src/lib/api.ts", import.meta.url))],
  bundle: true, write: false, platform: "node", format: "esm",
  define: { "import.meta.env.VITE_API_BASE": '""' },
});
const { fetchModelsConfig, saveModelContext, getContextStats, saveQuickModel } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);

test("model failures remain errors and retry reads fresh configuration", async () => {
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () => { throw new Error("Failed to fetch"); };
    await assert.rejects(fetchModelsConfig(), /无法连接/);
    globalThis.fetch = async () => new Response(JSON.stringify({ ok: true,
      data: { providers: {}, models: [], default_model: null } }));
    assert.equal((await fetchModelsConfig()).default_model, null);
    globalThis.fetch = async () => new Response(JSON.stringify({ ok: true,
      data: { providers: { demo: {} }, models: [{ id: "new-model" }], default_model: "new-model" } }));
    assert.equal((await fetchModelsConfig()).models[0].id, "new-model");
  } finally { globalThis.fetch = originalFetch; }
});

test("context settings update only the chosen model and can restore automatic settings", async () => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  try {
    globalThis.fetch = async (url, options) => {
      requests.push({ url, body: options?.body ? JSON.parse(options.body) : null });
      return new Response(JSON.stringify({ ok: true, data: { providers: {}, models: [] } }));
    };
    await saveModelContext("ark/seed", 1024000, 0.95);
    assert.deepEqual(requests[0].body, { model: { id: "ark/seed", context_window: 1024000, context_ratio: 0.95 } });
    await saveModelContext("ark/seed", null, null);
    assert.deepEqual(requests[1].body.model, { id: "ark/seed", context_window: null, context_ratio: null });
    await getContextStats("thread/sample", "ark/seed");
    const query = new URL(requests[2].url, "http://localhost").searchParams;
    assert.equal(query.get("thread_id"), "thread/sample");
    assert.equal(query.get("model"), "ark/seed");
  } finally { globalThis.fetch = originalFetch; }
});

test("quick model save carries the selected protocol", async () => {
  const originalFetch = globalThis.fetch;
  try {
    let request;
    globalThis.fetch = async (_url, options) => {
      request = JSON.parse(options.body);
      return new Response(JSON.stringify({ ok: true, data: { providers: {}, models: [] } }));
    };
    await saveQuickModel({ id: "example/model", base_url: "https://example.invalid", model: "model", wire_api: "anthropic" });
    assert.equal(request.model.wire_api, "anthropic");
  } finally { globalThis.fetch = originalFetch; }
});
