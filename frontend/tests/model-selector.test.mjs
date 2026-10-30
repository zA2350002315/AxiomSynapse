import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const bundle = await build({ entryPoints: [fileURLToPath(new URL("../src/lib/modelSelection.ts", import.meta.url))], bundle: true, write: false, platform: "node", format: "esm" });
const { filterModels } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);

test("models can be found by display name, id, or connection, ignoring case and whitespace", () => {
  const models = [{ id: "ark/seed-pro", label: "豆包", conn: "Volcengine" }, { id: "openai/gpt", label: "GPT", conn: "OpenAI" }];
  assert.deepEqual(filterModels(models, " SEED "), [models[0]]);
  assert.deepEqual(filterModels(models, "openai"), [models[1]]);
  assert.deepEqual(filterModels(models, "豆包"), [models[0]]);
  assert.deepEqual(filterModels(models, "missing"), []);
  assert.deepEqual(filterModels(models, "  "), models);
});
