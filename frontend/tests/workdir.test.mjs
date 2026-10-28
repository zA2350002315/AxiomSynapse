import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";
import { readFile } from "node:fs/promises";

globalThis.localStorage = { getItem: () => null };
const bundle = await build({
  stdin: {
    contents: 'export { fetchSettings, saveSettings, fetchInterruptedSessions } from "./src/lib/api"; export { useUi } from "./src/store/ui";',
    resolveDir: fileURLToPath(new URL("..", import.meta.url)),
  },
  bundle: true, write: false, platform: "node", format: "esm",
  define: { "import.meta.env.VITE_API_BASE": '""' },
});
const { fetchSettings, saveSettings, fetchInterruptedSessions, useUi } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);
const respond = (data) => new Response(JSON.stringify({ ok: true, data }));

test("recovery list reports errors instead of presenting an empty list", async () => {
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () => new Response(JSON.stringify({ ok: false, error: "检查点读取失败，请重试" }), { status: 503 });
    await assert.rejects(fetchInterruptedSessions(), /检查点读取失败/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("system settings sections are rendered once", async () => {
  const source = await readFile(new URL("../src/components/settings/GeneralPane.tsx", import.meta.url), "utf8");
  for (const heading of ["文件快照", "用量统计", "第三方服务"]) {
    assert.equal(source.split(`{/* ===== ${heading} ===== */}`).length - 1, 1);
  }
});

test("directory displays follow confirmed settings and retain the last value on failure", async () => {
  const originalFetch = globalThis.fetch;
  const changes = [];
  const unsubscribe = useUi.subscribe((state) => changes.push(state.workdir));
  try {
    globalThis.fetch = async () => respond({ workdir: "C:\\AMS\\workspace" });
    await fetchSettings();
    assert.equal(useUi.getState().workdir, "C:\\AMS\\workspace");

    globalThis.fetch = async () => respond({ workdir: "C:\\AMS\\docs" });
    await saveSettings({ workdir: "C:/AMS/docs" });
    assert.equal(useUi.getState().workdir, "C:\\AMS\\docs");
    assert.deepEqual(changes, ["C:\\AMS\\workspace", "C:\\AMS\\docs"]);

    globalThis.fetch = async () => new Response(JSON.stringify({ ok: false, error: "save failed" }));
    await assert.rejects(saveSettings({ workdir: "missing" }));
    assert.equal(useUi.getState().workdir, "C:\\AMS\\docs");

    let finishRead;
    globalThis.fetch = async (_url, options) => options?.method === "POST"
      ? respond({ workdir: "C:\\AMS\\examples" })
      : new Promise((resolve) => { finishRead = resolve; });
    const oldRead = fetchSettings();
    await saveSettings({ workdir: "C:\\AMS\\examples" });
    finishRead(respond({ workdir: "C:\\AMS\\docs" }));
    await oldRead;
    assert.equal(useUi.getState().workdir, "C:\\AMS\\examples");
  } finally {
    unsubscribe();
    globalThis.fetch = originalFetch;
  }
});
