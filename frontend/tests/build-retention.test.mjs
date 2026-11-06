import assert from "node:assert/strict";
import { test } from "node:test";
import { readFile } from "node:fs/promises";
import { transform } from "esbuild";
import { runInNewContext } from "node:vm";

test("building a new version retains chunks needed by an open page", async () => {
  const source = await readFile(new URL("../vite.config.ts", import.meta.url), "utf8");
  const { code } = await transform(source, { loader: "ts", format: "cjs" });
  const files = new Set(["old-settings.js", "old-settings.css", "new-entry.js"]);
  const fs = { existsSync: () => true, readdirSync: () => [...files], unlinkSync: path => files.delete(path.split("/").at(-1)) };
  const module = { exports: {} };
  runInNewContext(code, { module, exports: module.exports, __dirname: "/fixture/frontend", console,
    require: name => name === "vite" ? { defineConfig: x => x } : name === "@vitejs/plugin-react" ? () => ({}) : name === "node:fs" ? fs : { resolve: (...parts) => parts.join("/"), join: (...parts) => parts.join("/"), basename: x => x.split("/").at(-1) },
  });
  const config = module.exports.default;
  assert.equal(config.build.emptyOutDir, false);
  for (const plugin of config.plugins) if (plugin.writeBundle) await plugin.writeBundle({}, { "assets/new-entry.js": {} });
  assert.ok(files.has("old-settings.js"));
  assert.ok(files.has("old-settings.css"));
});
