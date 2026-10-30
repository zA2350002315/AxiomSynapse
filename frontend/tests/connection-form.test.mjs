import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const bundle = await build({ entryPoints: [fileURLToPath(new URL("../src/lib/providerPresets.ts", import.meta.url))], bundle: true, write: false, platform: "node", format: "esm" });
const { findPreset, parseModelInput, selectedModels } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);

test("uncommitted model IDs are included once when saving", () => {
  assert.deepEqual(parseModelInput(" model-a，model-b  model-a "), ["model-a", "model-b"]);
  assert.deepEqual(selectedModels(["model-a"], ["model-b", "model-c"], {"model-b": true}, "model-c,model-d"), ["model-a", "model-c", "model-d", "model-b"]);
});

test("doubao plan preset supplies its correct endpoint", () => {
  const preset = findPreset("volcengine-plan");
  assert.equal(preset.base_url, "https://ark.cn-beijing.volces.com/api/plan/v3");
  assert.equal(preset.wire_api, "chat");
});
