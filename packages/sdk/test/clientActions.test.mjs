import assert from "node:assert/strict";
import test from "node:test";
import { VauxrClient } from "../dist/index.js";

function installMockWebSocket() {
  const sockets = [];
  class MockWebSocket {
    static OPEN = 1;
    static CLOSED = 3;
    constructor(url) {
      this.url = url;
      this.readyState = MockWebSocket.OPEN;
      this.sent = [];
      sockets.push(this);
      queueMicrotask(() => this.onopen?.());
    }
    send(data) {
      this.sent.push(JSON.parse(data));
    }
    close() {
      this.readyState = MockWebSocket.CLOSED;
      this.onclose?.({ code: 1000, reason: "" });
    }
    emitMessage(obj) {
      this.onmessage?.({ data: JSON.stringify(obj) });
    }
  }
  const previous = globalThis.WebSocket;
  globalThis.WebSocket = MockWebSocket;
  return {
    sockets,
    restore() {
      globalThis.WebSocket = previous;
    },
  };
}

const noopAudio = {
  setOutputVolume() {},
  setPlaybackRate() {},
  queuePlayback() {},
  resetPlayback() {},
  stopPlayback() {},
  startCapture: async () => {},
  stopCapture() {},
};

test("VauxrClient advertises clientActions in hello and replies to client.action.request", async () => {
  const mock = installMockWebSocket();
  try {
    const handled = [];
    const client = new VauxrClient({
      audio: noopAudio,
      reconnect: false,
      clientActions: [
        {
          name: "ui.navigate",
          description: "Open a view in the Vauxr web portal.",
          params_schema: {
            type: "object",
            properties: { view: { type: "string", enum: ["home", "plugins"] } },
            required: ["view"],
            additionalProperties: false,
          },
          handler: async (params) => {
            handled.push(params);
            return { status: "ok", data: { view: params.view } };
          },
        },
      ],
    });

    client.connect("ws://127.0.0.1:8765/device", "web-1", "tok-1");
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(mock.sockets.length, 1);
    const ws = mock.sockets[0];

    // 1. Hello frame advertises declared actions without handler functions.
    const hello = ws.sent[0];
    assert.equal(hello.type, "hello");
    assert.equal(hello.actions.length, 1);
    assert.equal(hello.actions[0].name, "ui.navigate");
    assert.deepEqual(hello.actions[0].params_schema.required, ["view"]);

    // 2. Authenticate via server hello, then send client.action.request.
    ws.emitMessage({ type: "hello", pipeline_mode: "pipeline" });
    ws.emitMessage({
      type: "client.action.request",
      request_id: "req-42",
      name: "ui.navigate",
      params: { view: "plugins" },
    });
    await new Promise((r) => setTimeout(r, 10));

    assert.deepEqual(handled, [{ view: "plugins" }]);
    const reply = ws.sent.find((m) => m.type === "client.action.result");
    assert.deepEqual(reply, {
      type: "client.action.result",
      request_id: "req-42",
      status: "ok",
      data: { view: "plugins" },
    });

    // 3. Unknown action replies with status=failed.
    ws.emitMessage({
      type: "client.action.request",
      request_id: "req-43",
      name: "unknown.action",
      params: {},
    });
    await new Promise((r) => setTimeout(r, 10));
    const failed = ws.sent.find((m) => m.request_id === "req-43");
    assert.equal(failed.type, "client.action.result");
    assert.equal(failed.status, "failed");

    client.disconnect();
  } finally {
    mock.restore();
  }
});
