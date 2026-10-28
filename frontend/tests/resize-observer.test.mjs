import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const output = await build({ entryPoints: [fileURLToPath(new URL("../src/lib/clientLog.ts", import.meta.url))], bundle: true, write: false, platform: "node", format: "esm" });
const { isResizeObserverNotification } = await import(`data:text/javascript;base64,${Buffer.from(output.outputFiles[0].text).toString("base64")}`);

test("recognizes only browser ResizeObserver delivery notifications", () => {
  assert.equal(isResizeObserverNotification("ResizeObserver loop completed with undelivered notifications."), true);
  assert.equal(isResizeObserverNotification("ResizeObserver loop limit exceeded"), true);
  assert.equal(isResizeObserverNotification("ResizeObserver failed to initialize"), false);
  assert.equal(isResizeObserverNotification("other application error"), false);
});
