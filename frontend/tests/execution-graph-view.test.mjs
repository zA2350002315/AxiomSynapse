import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

const bundle = await build({
  entryPoints: [fileURLToPath(new URL("../src/components/chat/ExecutionGraph.tsx", import.meta.url))],
  bundle: true, write: false, platform: "node", format: "cjs", external: ["react"], loader: { ".css": "empty" },
});
const nodeRequire = createRequire(import.meta.url);
function component(selected = null) {
  let index = 0;
  const hooks = { ...nodeRequire("react"), useId: () => "graph", useMemo: (fn) => fn(),
    useState: () => [index++ === 0 ? true : selected, () => {}] };
  const mod = { exports: {} };
  new Function("require", "module", "exports", bundle.outputFiles[0].text)(
    (name) => name === "react" ? hooks : nodeRequire(name), mod, mod.exports);
  return mod.exports.ExecutionGraph;
}
const event = (event, node, step, extra = {}) => ({ event, node, step, thread_id: "a", ts: "2026-11-05T00:00:00Z", ...extra });

test("running view shows only observed nodes, including repeated visits", () => {
  const html = renderToStaticMarkup(createElement(component(), { streaming: true, events: [
    event("run_start"), event("node_start", "llm_node", 0), event("node_end", "llm_node", 1),
    event("node_start", "tool_node", 1), event("node_end", "tool_node", 2), event("node_start", "llm_node", 2),
  ] }));
  assert.equal((html.match(/模型推理/g) || []).length, 3); // heading plus two actual visits
  assert.match(html, /工具执行/);
  assert.match(html, /进行中/);
  assert.doesNotMatch(html, /任务规划|检查结果/);
});

test("selected tool node shows recorded results and failures", () => {
  const html = renderToStaticMarkup(createElement(component("0:tool_node:0"), { events: [
    event("run_start"), event("node_start", "tool_node", 0),
    event("node_end", "tool_node", 1, { tool: { name: "read_file", ok: true, calls: [
      { name: "read_file", ok: true, result_preview: "真实结果" }, { name: "search", ok: false, error: "失败详情" },
    ] } }),
  ] }));
  assert.match(html, /过程含异常/);
  assert.match(html, /真实结果/);
  assert.match(html, /失败详情/);
  assert.match(html, /失败/);
});

test("an ended run does not leave an incomplete node marked running", () => {
  const html = renderToStaticMarkup(createElement(component(), { streaming: true, events: [
    event("run_start"), event("node_start", "tool_node", 0), event("run_end", undefined, undefined, { status: "error" }),
  ] }));
  assert.match(html, /未结束/);
  assert.doesNotMatch(html, /进行中/);
});

test("run errors are visible even if the last node ended normally", () => {
  const html = renderToStaticMarkup(createElement(component(), { events: [
    event("run_start"), event("node_end", "llm_node", 1), event("run_end", undefined, undefined, { status: "error" }),
  ] }));
  assert.match(html, /过程含异常/);
});
