import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const bundle = await build({ entryPoints: [fileURLToPath(new URL("../src/lib/collabView.ts", import.meta.url))], bundle: true, write: false, platform: "node", format: "esm" });
const { groupCollabMessages, mentionAtCursor, nearBottom } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);

test("parallel calls pair only by their stable id and member", () => {
  const msg = (id, sender, type, call) => ({ msg_id: id, sender_id: sender, msg_type: type, metadata: { [type]: { tool_call_id: call } } });
  const messages = [msg("1", "a", "tool_call", "x"), msg("2", "a", "tool_call", "y"), msg("3", "a", "tool_result", "y"), msg("4", "a", "tool_result", "x"), msg("5", "b", "tool_result", "x"), msg("6", "a", "tool_result", "")];
  const items = groupCollabMessages(messages);
  assert.equal(items.length, 4);
  assert.equal(items[0].result.msg_id, "4");
  assert.equal(items[1].result.msg_id, "3");
  assert.equal(items[2].start, undefined);
  assert.equal(items[3].kind, "message");
});

test("mention query follows the cursor and scrolling respects the reader", () => {
  assert.deepEqual(mentionAtCursor("hello @研究 world", 9), { start: 6, query: "研究" });
  assert.equal(mentionAtCursor("hello world", 5), null);
  assert.equal(nearBottom(900, 500, 380), true);
  assert.equal(nearBottom(900, 500, 200), false);
});
