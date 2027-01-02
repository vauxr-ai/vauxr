import test from "node:test";
import assert from "node:assert/strict";
import { VauxrClient, VauxrState } from "@vauxr/sdk";

function fixture(options) {
  const sent = [];
  let transport;
  const transports = [];
  class DeviceSocket {
    static OPEN = 1;
    constructor() { transport = this; transports.push(this); }
    readyState = 0;
    send(data) { sent.push(typeof data === "string" ? JSON.parse(data) : [...new Uint8Array(data)]); }
    close() { this.readyState = 3; }
    open() { this.readyState = 1; this.onopen(); }
    json(value) { this.onmessage({ data: JSON.stringify(value) }); }
    pcm(type) { this.onmessage({ data: new Uint8Array([type, 0, 0, 0x34, 0x12]).buffer }); }
  }
  globalThis.WebSocket = DeviceSocket;
  const output = [];
  let volume, muted, capture;
  const audio = {
    startCapture: async () => {}, stopCapture() {}, stopPlayback() {}, preparePlayback() {},
    configure(options) { capture = options.onPcmChunk; },
    setOutputVolume(value) { volume = value; }, setMuted(value) { muted = value; },
    cue() {}, setPlaybackRate() {}, resetPlayback() {},
    queuePlayback(pcm) { output.push([...new Uint8Array(pcm)]); },
  };
  const states = [];
  const client = new VauxrClient({ audio, onState: state => states.push(state), ...options });
  client.connect("wss://example.test/device", "test-device", "scoped-token");
  transport.open();
  transport.json({ type: "hello" });
  return { client, audio, sent, transport, transports, states, output,
    input: () => capture?.(Int16Array.of(0x1234)),
    outputSettings: () => ({ volume, muted }),
  };
}

test("scoped hello, authenticated ready gate, Pipeline PCM, follow-up and announcement", async () => {
  const t = fixture();
  assert.deepEqual(t.sent[0], { type: "hello", device_id: "test-device", token: "scoped-token",
    caps: ["ws", "webrtc", "realtime.followup"] });
  assert.equal(t.client.state, VauxrState.IDLE);
  assert.equal(t.client.mode, "pipeline");
  await t.client.action();
  assert.equal(t.client.state, VauxrState.LISTENING);
  t.input();
  assert.equal(t.sent.at(-1).type, "voice.start");
  t.transport.json({ type: "ready" });
  t.input();
  assert.deepEqual(t.sent.at(-1), [1, 0, 0, 0x34, 0x12]);
  t.client.endUtterance();
  assert.equal(t.client.state, VauxrState.PROCESSING);
  t.transport.json({ type: "transcript", text: "Pipeline transcript" });
  assert.equal(t.client.state, VauxrState.PROCESSING);
  t.transport.pcm(2); // Drop stale PCM until the response starts.
  assert.deepEqual(t.output, []);
  t.transport.json({ type: "audio.start", sample_rate: 22050 });
  t.transport.pcm(2);
  assert.equal(t.client.state, VauxrState.SPEAKING);
  t.transport.json({ type: "audio.end", follow_up: true });
  assert.equal(t.client.state, VauxrState.IDLE);
  t.client.cancel();
  t.transport.pcm(3);
  assert.equal(t.client.state, VauxrState.ANNOUNCING);
  assert.deepEqual(t.output, [[0x34, 0x12], [0x34, 0x12]]);
  t.transport.json({ type: "audio.end", follow_up: false });
  assert.equal(t.client.state, VauxrState.IDLE);
});

test("gesture/status/control messages and synchronous cancellation of wake and capture", async () => {
  let wake;
  const t = fixture({ wakeWord: { async start(options) { wake = options; } } });
  t.client.button("double_press");
  assert.deepEqual(t.sent.at(-1), { type: "device.button", button: "action", gesture: "double_press" });
  t.transport.json({ type: "device.control", command: "set_volume", params: { volume: 47 } });
  assert.deepEqual(t.sent.at(-1), { type: "device.status", volume: 47 });
  t.transport.json({ type: "device.control", command: "mute" });
  assert.deepEqual(t.outputSettings(), { volume: 0.47, muted: true });
  assert.deepEqual(t.sent.at(-1), { type: "device.status", volume: 0 });
  await t.client.armWake();
  t.client.setMicrophoneMuted(true);
  assert.equal(wake.signal.aborted, true);
  wake.onWake();
  await t.client.action();
  assert.ok(!t.sent.some(message => message.type === "voice.start"));
  t.client.disconnect();
  assert.equal(t.client.state, VauxrState.DISCONNECTED);
});

test("transport errors reach onError and socket close releases active media", async () => {
  const errors = [];
  const t = fixture({ onError: error => errors.push(error.message) });
  let stops = 0;
  t.audio.stopCapture = () => { stops++; };
  await t.client.action();
  t.transport.onerror();
  assert.notEqual(t.client.state, VauxrState.ERROR);
  assert.equal(errors.length, 0);
  t.transport.onclose();
  assert.equal(stops, 1);
  t.client.button("long_press");
  assert.equal(t.sent.at(-1).type, "voice.start");
  t.client.disconnect();
});

test("Action stops receive-only Pipeline playback even with microphone muted", async () => {
  const t = fixture();
  t.client.setMicrophoneMuted(true);
  t.transport.pcm(3);
  assert.equal(t.client.state, VauxrState.ANNOUNCING);
  await t.client.action();
  assert.equal(t.client.state, VauxrState.IDLE);
  assert.equal(t.sent.at(-1).type, "abort");
});

for (const returnMode of ["pipeline", "standard"]) {
  test(`Live does not send voice.end and returns to Pipeline via ${returnMode}`, async () => {
    const t = fixture();
    let mediaState = "stopped";
    Object.defineProperty(t.client.realtime, "state", { get: () => mediaState });
    t.client.realtime.start = async () => { mediaState = "listening"; };
    t.client.realtime.resume = () => { mediaState = "listening"; };
    t.client.realtime.stop = () => { mediaState = "stopped"; };

    t.client.setMode("live");
    assert.equal(t.client.mode, "live");
    await t.client.action();
    assert.equal(t.client.state, VauxrState.LISTENING);
    const frames = t.sent.length;
    t.client.endUtterance();
    assert.equal(t.sent.length, frames);
    t.client.socket.setState("processing");
    assert.equal(t.client.state, VauxrState.LISTENING);
    mediaState = "follow-up";
    assert.equal(t.client.state, VauxrState.FOLLOW_UP);
    mediaState = "standby";
    assert.equal(t.client.state, VauxrState.STANDBY);
    await t.client.action();
    assert.equal(t.client.state, VauxrState.LISTENING);
    t.client.setMode(returnMode);
    assert.equal(t.client.mode, "pipeline");
    assert.equal(t.client.state, VauxrState.IDLE);
  });


}

test("reconnect releases media and rearms wake only after authenticated hello", async () => {
  const savedTimeout = globalThis.setTimeout, savedClear = globalThis.clearTimeout;
  const savedRandom = Math.random;
  let retry;
  globalThis.setTimeout = fn => { retry = fn; return 1; };
  globalThis.clearTimeout = () => { retry = undefined; };
  Math.random = () => 0.5;
  const starts = [];
  const t = fixture({ wakeWord: { async start(options) { starts.push(options); } } });
  try {
    await t.client.armWake();
    t.transport.onclose({code: 1006});
    assert.equal(starts[0].signal.aborted, true);
    assert.equal(t.client.state, VauxrState.CONNECTING);
    retry();
    const replacement = t.transports[1];
    replacement.open();
    replacement.json({type: "ready"});
    assert.equal(starts.length, 1);
    replacement.json({type: "hello"});
    assert.equal(t.client.state, VauxrState.IDLE);
    assert.equal(starts.length, 2);
    t.transport.json({type: "hello"});
    assert.equal(starts.length, 2);
  } finally {
    t.client.disconnect();
    globalThis.setTimeout = savedTimeout; globalThis.clearTimeout = savedClear; Math.random = savedRandom;
  }
});


test("Live negotiation projects listening once capture is ready without changing action or end guards", async () => {
  const t = fixture();
  let mediaState = "connecting", captureReady = false, stops = 0;
  Object.defineProperty(t.client.realtime, "state", { get: () => mediaState });
  Object.defineProperty(t.client.realtime, "captureReady", { get: () => captureReady });
  t.client.realtime.stop = () => { stops++; mediaState = "stopped"; captureReady = false; };
  assert.equal(t.client.state, VauxrState.CONNECTING);
  captureReady = true;
  assert.equal(t.client.state, VauxrState.LISTENING);
  const before = t.sent.length;
  t.client.endUtterance();
  assert.equal(stops, 0);
  assert.equal(t.sent.length, before);
  t.client.socket.setState("connecting");
  assert.equal(t.client.state, VauxrState.CONNECTING);
  t.client.socket.setState("connected");
  await t.client.action();
  assert.equal(stops, 1);
  assert.equal(t.sent.at(-1).type, "abort");
  t.client.disconnect();
});

test("audio.start sample rate flows into 0x03 push audio in idle and WebRTC standby", () => {
  const rates = [];
  let resets = 0;
  const t = fixture();
  t.audio.setPlaybackRate = rate => rates.push(rate);
  t.audio.resetPlayback = () => { resets++; };

  // Idle / stopped state: audio.start advertises 24000Hz before 0x03 push audio.
  t.transport.json({ type: "audio.start", sample_rate: 24000 });
  t.transport.pcm(2); // Turn TTS without an active turn stays dropped.
  assert.deepEqual(t.output, []);
  t.transport.pcm(3);
  assert.equal(t.client.state, VauxrState.ANNOUNCING);
  assert.deepEqual(rates, [24000]);
  assert.deepEqual(t.output, [[0x34, 0x12]]);
  t.transport.json({ type: "audio.end", follow_up: false });
  assert.equal(t.client.state, VauxrState.IDLE);
  assert.equal(resets, 1);

  // WebRTC standby state: 0x03 push audio plays at advertised sample rate and returns to standby.
  let mediaState = "standby";
  Object.defineProperty(t.client.realtime, "state", { get: () => mediaState });
  assert.equal(t.client.state, VauxrState.STANDBY);
  t.transport.json({ type: "audio.start", sample_rate: 16000 });
  t.transport.pcm(3);
  assert.equal(t.client.state, VauxrState.ANNOUNCING);
  assert.deepEqual(rates, [24000, 16000]);
  assert.deepEqual(t.output, [[0x34, 0x12], [0x34, 0x12]]);
  t.transport.json({ type: "audio.end", follow_up: false });
  assert.equal(t.client.state, VauxrState.STANDBY);
  assert.equal(resets, 2);
  t.client.disconnect();
});

test("createRealtime clearError clears stale realtime error state", () => {
  const t = fixture();
  const rt = t.client.realtime;
  // Trigger a startup failure without RTCPeerConnection so error becomes non-empty.
  return rt.start("dev", "tok", "live", "/device/webrtc/offer").then(() => {
    assert.ok(rt.error.length > 0);
    assert.equal(t.client.state, VauxrState.ERROR);
    rt.clearError();
    assert.equal(rt.error, "");
    assert.equal(t.client.state, VauxrState.IDLE);
    t.client.disconnect();
  });
});

test("setMicrophoneMuted mutes outbound mic without aborting or stopping an active turn", async () => {
  const t = fixture();
  let stopped = 0;
  const mutedCalls = [];
  let mediaState = "processing";
  Object.defineProperty(t.client.realtime, "state", { get: () => mediaState });
  t.client.realtime.stop = () => { stopped++; mediaState = "stopped"; };
  t.client.realtime.setMicMuted = value => { mutedCalls.push(value); };

  t.client.setMicrophoneMuted(true);
  assert.deepEqual(mutedCalls, [true]);
  assert.equal(stopped, 0);
  assert.ok(!t.sent.some(message => message.type === "abort"));

  t.client.setMicrophoneMuted(false);
  assert.deepEqual(mutedCalls, [true, false]);
  assert.equal(stopped, 0);
  t.client.disconnect();
});
