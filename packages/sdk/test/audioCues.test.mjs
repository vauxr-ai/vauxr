import { test } from "node:test";
import assert from "node:assert/strict";
import { synthesizeCue } from "../dist/audioCues.js";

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

test("boot has a 1.5-second, smoothly windowed harmonic pad", () => {
  const pcm = synthesizeCue("boot", 24000);
  assert.equal(pcm.length, 36000);
  assert.equal(pcm[0], 0);
  assert.ok(Math.abs(pcm.at(-1)) < .00001);
  assert.ok(pcm.some(value => value > .04));
});
