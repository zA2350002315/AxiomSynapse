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

test("context offers 256K, 512K and the model maximum", () => {
  const html = render(ModelContextForm, { model: { id: "m", detected_context_window: 922000, context_window: 512000, context_ratio: 0.95 }, disabled: false, onSaved: () => {} });
  for (const label of ["短", "中", "长", "256,000", "512,000", "922,000"]) assert.match(html, new RegExp(label));
  assert.match(html, /aria-pressed="true"[^>]*>\s*<strong>中/);
  assert.match(html, /高级设置/);
  assert.doesNotMatch(html, /短为 256K|实际整理阈值|按模型分别保存/);
  const unknown = render(ModelContextForm, { model: { id: "m", context_window: 500000, context_ratio: 0.82 }, disabled: false, onSaved: () => {} });
  assert.match(unknown, /无法识别模型窗口/);
  assert.match(unknown, /class="context-preset"[^>]*disabled/);
  const small = render(ModelContextForm, { model: { id: "m", detected_context_window: 128000 }, disabled: false, onSaved: () => {} });
  assert.match(small, /低于 256,000/);
  assert.equal((small.match(/class="context-preset"[^>]*disabled/g) || []).length, 3);
});

test("selecting a preset saves the length and retains the existing ratio", async () => {
  const nodeRequire = createRequire(import.meta.url);
  const hooks = { ...nodeRequire("react"), useState: (value) => [value, () => {}] };
  const testModule = { exports: {} };
  new Function("require", "module", "exports", bundle.outputFiles[0].text)(
    (name) => name === "react" ? hooks : nodeRequire(name), testModule, testModule.exports);
  const originalFetch = globalThis.fetch;
  const requests = [];
  let saved = false;
  try {
    globalThis.fetch = async (_url, options) => {
      requests.push(JSON.parse(options.body));
      return new Response(JSON.stringify({ ok: true, data: { models: [] } }));
    };
    const form = testModule.exports.ModelContextForm({ model: { id: "m", detected_context_window: 922000, context_window: 50000, context_ratio: 0.82 },
      disabled: false, onSaved: () => { saved = true; } });
    const presets = form.props.children[0].props.children[0].props.children;
    presets[1].props.onClick();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepEqual(requests[0], { model: { id: "m", context_window: 512000, context_ratio: 0.82 } });
    presets[0].props.onClick();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepEqual(requests[1], { model: { id: "m", context_window: 256000, context_ratio: 0.82 } });
    presets[2].props.onClick();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepEqual(requests[2], { model: { id: "m", context_window: null, context_ratio: 0.82 } });
    assert.equal(saved, true);
  } finally { globalThis.fetch = originalFetch; }
});
