import { createHash } from "node:crypto";
import { test } from "node:test";
import assert from "node:assert/strict";
import { synthesizeCue } from "../dist/audioCues.js";
import { createWebAudioAdapter } from "../dist/createWebAudioAdapter.js";

test("feedback timing has 140 ms tones, silent 40 ms gaps, and clickless edges", () => {
  const rate = 48000;
  for (const [cue, notes] of [["stop", 2], ["goodbye", 2], ["double_press", 2], ["triple_press", 3], ["long_press", 4]]) {
    const pcm = synthesizeCue(cue, rate);
    assert.equal(pcm.length, 6720 * notes + 1920 * (notes - 1));
    for (let i = 0; i < notes; i++) {
      const start = i * 8640;
      assert.ok(pcm[start] === 0 && pcm[start + 6719] === 0);
      assert.ok(pcm.slice(start + 6720, start + 8640).every(value => value === 0));
    }
  }
  assert.deepEqual(synthesizeCue("stop", rate), synthesizeCue("goodbye", rate));
  const goodbye = synthesizeCue("goodbye", rate);
  assert.ok(Math.abs(goodbye[900] - .18 * Math.sin(2 * Math.PI * 660 * 900 / rate)) < 1e-7);
  assert.ok(Math.abs(goodbye[8640 + 900] - .18 * Math.sin(2 * Math.PI * 440 * 900 / rate)) < 1e-7);
});

test("boot plays the exact canonical 1.5-second startup PCM at its native rate", (t) => {
  const start = t.mock.fn();
  const copyToChannel = t.mock.fn();
  const createBuffer = t.mock.fn(() => ({ copyToChannel }));
  const previous = Object.getOwnPropertyDescriptor(globalThis, "AudioContext");
  t.after(() => previous
    ? Object.defineProperty(globalThis, "AudioContext", previous)
    : delete globalThis.AudioContext);
  globalThis.AudioContext = class {
    sampleRate = 48000;
    state = "running";
    createGain() { return { gain: {}, connect() {} }; }
    createBuffer = createBuffer;
    createBufferSource() { return { start, connect() {} }; }
  };
  createWebAudioAdapter().cue("boot");
  assert.deepEqual(createBuffer.mock.calls[0].arguments, [1, 24000, 16000]);
  assert.equal(start.mock.callCount(), 1);
  const [samples, channel] = copyToChannel.mock.calls[0].arguments;
  assert.equal(channel, 0);
  assert.equal(samples.length, 24000);
  assert.ok(samples.some(value => value !== 0));
  const pcm = Buffer.alloc(samples.length * 2);
  samples.forEach((sample, i) => pcm.writeInt16LE(sample * 32768, i * 2));
  assert.equal(createHash("sha256").update(pcm).digest("hex"),
    "14b66a8e42e4fb2c2b9099227631d012d79eb32f0f98b8f557be8dac5e0c4e10");
});
