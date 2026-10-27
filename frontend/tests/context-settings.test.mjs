import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

globalThis.localStorage = { getItem: () => null };
const bundle = await build({
  entryPoints: [fileURLToPath(new URL("../src/components/input/ContextSettings.tsx", import.meta.url))],
  bundle: true, write: false, platform: "node", format: "cjs", external: ["react"],
  define: { "import.meta.env.VITE_API_BASE": '""' },
});
const compiled = { exports: {} };
new Function("require", "module", "exports", bundle.outputFiles[0].text + "\n//# sourceURL=context-settings-test.cjs")(
  createRequire(import.meta.url), compiled, compiled.exports);
const { ContextSettings, ModelContextForm } = compiled.exports;
const render = (Component, props) => renderToStaticMarkup(createElement(Component, props));

test("composer context control requires a selected model and exposes its dialog state", () => {
  const empty = render(ContextSettings, { model: "" });
  assert.match(empty, /disabled=""/);
  assert.match(empty, /请先选择模型/);
  const selected = render(ContextSettings, { model: "ark/seed" });
  assert.doesNotMatch(selected, /disabled=""/);
  assert.match(selected, /aria-haspopup="dialog"/);
  assert.match(selected, /aria-expanded="false"/);
});

test("automatic context keeps the window empty and shows the detected limit and default percentage", () => {
  const html = render(ModelContextForm, { model: { id: "ark/seed", detected_context_window: 1024000 },
    disabled: false, onSaved: () => {} });
  assert.match(html, /placeholder="自动：1,024,000"/);
  assert.match(html, /value=""/);
  assert.match(html, /value="90"/);
  assert.match(html, /恢复自动/);
});

test("manual context roundtrips its values and respects read-only configuration", () => {
  const html = render(ModelContextForm, { model: { id: "other/model", context_window: 500000, context_ratio: 0.95 },
    disabled: true, onSaved: () => {} });
  assert.match(html, /value="500000"/);
  assert.match(html, /value="95"/);
  assert.match(html, /<fieldset disabled=""/);
  assert.match(html, /当前配置为只读/);
});
