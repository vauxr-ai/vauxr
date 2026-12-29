import assert from "node:assert/strict";
import test from "node:test";
import {
  ENROLL_SAMPLE_RATE,
  MIC_HISTORY_MS,
  createMicHistory,
  downsampleTo16k,
  encodePcm16ToWavBase64,
  encodeWavBytes,
} from "../dist/index.js";

test("wavEncoder downsamples 48kHz audio to 16kHz and emits valid PCM16 WAV", () => {
  const input = new Float32Array(4800).fill(0.5);
  const out = downsampleTo16k(input, 48000);
  assert.equal(out.length, 1600);
  assert.ok(Math.abs(out[0] - 0.5) < 1e-4);

  const samples = new Float32Array(1600);
  for (let i = 0; i < samples.length; i++) {
    samples[i] = Math.sin((2 * Math.PI * 440 * i) / ENROLL_SAMPLE_RATE);
  }
  const bytes = encodeWavBytes(samples, ENROLL_SAMPLE_RATE);
  assert.equal(bytes.byteLength, 44 + 1600 * 2);
  assert.equal(String.fromCharCode(...bytes.slice(0, 4)), "RIFF");
  assert.equal(String.fromCharCode(...bytes.slice(8, 12)), "WAVE");

  const view = new DataView(bytes.buffer);
  assert.equal(view.getUint16(22, true), 1);
  assert.equal(view.getUint32(24, true), 16000);
  assert.equal(view.getUint16(34, true), 16);

  const b64 = encodePcm16ToWavBase64(samples, ENROLL_SAMPLE_RATE);
  assert.ok(b64.length > 100);
  assert.equal(atob(b64).slice(0, 4), "RIFF");
});

test("createMicHistory records samples, collapses repeated gaps, notifies subscribers, and prunes", () => {
  let now = 100;
  const history = createMicHistory(() => now);
  let notifications = 0;
  const unsub = history.subscribe(() => { notifications++; });
  const meter = {
    micRms: 0.005,
    noiseFloorRms: 0.004,
    quietThreshold: 0.01,
    prerollMs: 0,
    prerollState: "idle",
  };

  history.record(undefined); // Ignored when already empty.
  assert.equal(notifications, 0);

  now += 50;
  history.record(meter);
  now += 50;
  history.record(undefined);
  now += 50;
  history.record(undefined); // Collapses duplicate gap.
  assert.equal(notifications, 2);
  assert.deepEqual(
    history.snapshot().points.map((p) => p.sample?.prerollState),
    ["idle", undefined],
  );

  now += MIC_HISTORY_MS + 1;
  assert.equal(history.snapshot().points.length, 0);
  unsub();
});
