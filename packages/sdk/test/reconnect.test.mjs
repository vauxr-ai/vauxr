import test from 'node:test';
import assert from 'node:assert/strict';
import { createSocket } from '../dist/index.js';

function setup(reconnect = true) {
  const instances = [], timers = new Map(), delays = [];
  let next = 0;
  const original = { WebSocket: globalThis.WebSocket, setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout, random: Math.random };
  globalThis.setTimeout = (fn, delay) => { const id = ++next; timers.set(id, fn); delays.push(delay); return id; };
  globalThis.clearTimeout = id => timers.delete(id);
  Math.random = () => 0.5;
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    constructor() { instances.push(this); }
    sent = [];
    send(value) { this.sent.push(value); }
    close() { this.readyState = 3; }
    message(value) { this.onmessage({data: JSON.stringify(value)}); }
    end(code = 1006) { this.onclose({code}); }
  };
  const socket = createSocket({ reconnect, onReady() {}, onTranscript() {}, onAudioStart() {}, onAudioFrame() {}, onAudioEnd() {}, onError() {} });
  socket.connect('wss://example.test/device', 'device', 'token');
  return { socket, instances, timers, delays, tick() { const [id, fn] = timers.entries().next().value; timers.delete(id); fn(); }, restore() { socket.disconnect(); Object.assign(globalThis, {WebSocket: original.WebSocket, setTimeout: original.setTimeout, clearTimeout: original.clearTimeout}); Math.random = original.random; } };
}

test('retries transient loss, doubles until authenticated hello and ignores stale callbacks', () => {
  const f = setup({initialDelayMs: 1000, maxDelayMs: 4000});
  try {
    const first = f.instances[0]; first.end(); assert.equal(f.socket.state, 'connecting');
    assert.deepEqual(f.delays, [500]); f.tick();
    const second = f.instances[1]; first.message({type:'hello'}); assert.equal(f.socket.state, 'connecting');
    f.socket.sendAudioFrame(Int16Array.of(1));
    f.socket.sendJson({type:'abort'});
    assert.equal(second.sent.length, 0, 'no media or control before authentication');
    second.message({type:'ready'}); assert.equal(f.socket.state, 'connecting');
    second.end(); assert.deepEqual(f.delays, [500,1000]); f.tick();
    const third = f.instances[2]; third.message({type:'hello'}); assert.equal(f.socket.state, 'connected');
    third.end(); assert.deepEqual(f.delays, [500,1000,500]);
  } finally { f.restore(); }
});

test('disconnect, opt out, authorization errors and revocation stop retries', () => {
  for (const mode of ['disconnect','optout','unauthorized','forbidden','revoked']) {
    const f = setup(mode === 'optout' ? false : true);
    try {
      const ws = f.instances[0];
      if (mode === 'unauthorized' || mode === 'forbidden') ws.message({type:'error', code: mode.toUpperCase(), message:'denied'});
      if (mode === 'disconnect') { ws.end(); f.socket.disconnect(); }
      else ws.end(mode === 'revoked' ? 4003 : 1006);
      assert.equal(f.timers.size, 0, mode);
      assert.equal(f.socket.state, 'disconnected', mode);
    } finally { f.restore(); }
  }
});
