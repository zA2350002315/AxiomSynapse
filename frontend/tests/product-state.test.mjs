import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

test("connection fields and close action are locked during requests", async () => {
  const source = await readFile(new URL("../src/components/ConnectionModal.tsx", import.meta.url), "utf8");
  assert.match(source, /<fieldset[^>]*disabled=\{loading \|\| testing \|\| !cfg\}/);
  assert.match(source, /icon=\{<X \/>\}[^>]*disabled=\{loading \|\| testing\}/);
  assert.ok(source.indexOf("</fieldset>") > source.indexOf("测试连接"));
});

test("task tabs show execution and artifact tabs cleanly", async () => {
  const source = await readFile(new URL("../src/components/chat/ExecutionPanel.tsx", import.meta.url), "utf8");
  assert.match(source, /label: artifacts\.length \? `产物 \$\{artifacts\.length\}` : "产物"/);
  assert.doesNotMatch(source, /task-programs/);
});
