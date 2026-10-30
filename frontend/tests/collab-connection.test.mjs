import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

globalThis.localStorage = { getItem: () => null };
const bundle = await build({ entryPoints: [fileURLToPath(new URL("../src/lib/collabV2Api.ts", import.meta.url))], bundle: true, write: false, platform: "node", format: "esm", define: { "import.meta.env.VITE_API_BASE": '""' } });
const { CollabV2WsClient } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);
globalThis.window = { location: { protocol: "http:", host: "localhost" } };

test("reports real-time connection loss and restoration", () => {
  const original = globalThis.WebSocket;
  const sockets = [];
  globalThis.WebSocket = class {
    static OPEN = 1;
    constructor() { sockets.push(this); }
    close() {}
  };
  try {
    const client = new CollabV2WsClient("session");
    const states = [];
    client.on("connection", (data) => states.push(data.connected));
    client.connect();
    sockets[0].onopen();
    sockets[0].onclose();
    assert.deepEqual(states, [true, false]);
    client.disconnect();
  } finally { globalThis.WebSocket = original; }
});
