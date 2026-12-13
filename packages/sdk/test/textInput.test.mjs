import test from 'node:test';
import assert from 'node:assert/strict';
import { createSocket } from '../dist/index.js';

function setup() {
  const instances = [];
  const errors = [];
  const original = { WebSocket: globalThis.WebSocket };
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    constructor() { instances.push(this); }
    sent = [];
    send(value) { this.sent.push(value); }
    close() { this.readyState = 3; }
    message(value) { this.onmessage({ data: JSON.stringify(value) }); }
    end(code = 1006) { this.onclose({ code }); }
  };
  const socket = createSocket({
    reconnect: false,
    onReady() {},
    onTranscript() {},
    onAudioStart() {},
    onAudioFrame() {},
    onAudioEnd() {},
    onError(code, message) { errors.push({ code, message }); },
  });
  socket.connect('wss://example.test/device', 'device-1', 'token-1');
  const ws = instances[0];
  ws.onopen();
  ws.message({ type: 'hello' });
  return {
    socket,
    ws,
    errors,
    restore() {
      socket.disconnect();
      globalThis.WebSocket = original.WebSocket;
    },
  };
}

test('sendText sends text.input over WS and resolves on matching chat.reply', async () => {
  const f = setup();
  try {
    const reqId = 'a'.repeat(32);
    const pending = f.socket.sendText('  Hello world  ', { requestId: reqId });
    const sent = JSON.parse(f.ws.sent.at(-1));
    assert.deepEqual(sent, { type: 'text.input', request_id: reqId, text: 'Hello world' });
    f.ws.message({ type: 'chat.reply', request_id: reqId, text: 'Hi back' });
    assert.deepEqual(await pending, { requestId: reqId, text: 'Hi back' });
    assert.equal(f.errors.length, 0);
  } finally { f.restore(); }
});

test('sendText rejects on matching request error without triggering global onError', async () => {
  const f = setup();
  try {
    const reqId = 'b'.repeat(32);
    const pending = f.socket.chat('Test', { requestId: reqId });
    f.ws.message({ type: 'error', request_id: reqId, code: 'CHAT_ERROR', message: 'Busy' });
    await assert.rejects(pending, { message: 'Busy', code: 'CHAT_ERROR' });
    assert.equal(f.errors.length, 0);
  } finally { f.restore(); }
});

test('sendText rejects on disconnect, abort, and invalid input', async () => {
  const f = setup();
  try {
    await assert.rejects(f.socket.sendText('   '), /1 to 2000/);
    const controller = new AbortController();
    const aborted = f.socket.sendText('Cancel me', { signal: controller.signal });
    controller.abort();
    await assert.rejects(aborted, /aborted/);

    const pending = f.socket.sendText('Disconnect me');
    f.ws.end(1006);
    await assert.rejects(pending, /disconnected/);
    await assert.rejects(f.socket.sendText('After close'), /not connected/);
  } finally { f.restore(); }
});
