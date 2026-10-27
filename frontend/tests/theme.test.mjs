import assert from "node:assert/strict";
import { test } from "node:test";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { runInNewContext } from "node:vm";
import { build } from "esbuild";

const output = await build({
  entryPoints: [fileURLToPath(new URL("../src/lib/theme.ts", import.meta.url))],
  bundle: true, write: false, platform: "node", format: "esm",
});
const { initializeTheme, applyTheme } = await import(
  `data:text/javascript;base64,${Buffer.from(output.outputFiles[0].text).toString("base64")}`);
const html = await readFile(new URL("../index.html", import.meta.url), "utf8");
const startupScript = html.match(/<script>\s*([\s\S]*?)<\/script>/)[1];

for (const [saved, expected] of [[null, "dark"], ["dark", "dark"], ["light", "light"], ["invalid", "dark"]]) {
  test(`startup and application agree for saved theme ${saved}`, () => {
    const root = { dataset: {}, setAttribute: (_name, value) => { root.dataset.theme = value; } };
    let stored = saved;
    globalThis.document = { documentElement: root };
    globalThis.localStorage = { getItem: () => stored, setItem: (_key, value) => { stored = value; } };
    runInNewContext(startupScript, { document, localStorage });
    assert.equal(root.dataset.theme, expected);
    assert.equal(initializeTheme(), expected);
    assert.equal(root.dataset.theme, expected);
    assert.equal(stored, expected);
  });
}

test("theme selection survives reload and can switch both ways", () => {
  let stored;
  globalThis.document = { documentElement: { dataset: {} } };
  globalThis.localStorage = { getItem: () => stored, setItem: (_key, value) => { stored = value; } };
  for (const theme of ["light", "dark"]) {
    assert.equal(applyTheme(theme), theme);
    assert.equal(initializeTheme(), theme);
    assert.equal(document.documentElement.dataset.theme, theme);
  }
});

test("blocked browser storage still allows startup and theme changes", () => {
  globalThis.document = { documentElement: { dataset: {}, setAttribute: (_name, value) => { document.documentElement.dataset.theme = value; } } };
  globalThis.localStorage = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } };
  runInNewContext(startupScript, { document, localStorage });
  assert.equal(document.documentElement.dataset.theme, "dark");
  assert.equal(initializeTheme(), "dark");
  assert.equal(applyTheme("light"), "light");
});
