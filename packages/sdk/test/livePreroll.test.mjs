import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

function processor(sampleRate = 1000, processorOptions) {
  let Processor;
  const telemetry = [];
  runInNewContext(readFileSync(new URL("../dist/live-preroll.worklet.js", import.meta.url), "utf8"), {
    sampleRate,
    AudioWorkletProcessor: class { port = { postMessage: sample => telemetry.push(sample) }; },
    registerProcessor: (_, impl) => { Processor = impl; },
  });
  const impl = new Processor({ processorOptions });
  return {
    telemetry,
    message: data => impl.port.onmessage({ data }),
    render(input, size = input.length) {
      const output = new Float32Array(size);
      impl.process(input ? [[Float32Array.from(input)]] : [[]], [[output]]);
      return [...output];
    },
  };
}

const block = (sample, length = 10) => Array(length).fill(sample);
const repeat = (count, sample) => Array.from({ length: count }, () => block(sample));
const play = (pcm, blocks) => blocks.flatMap(samples => pcm.render(samples));
const float = samples => [...Float32Array.from(samples)];
const noise = 0.005;
const speech = 0.13;
const calibrated = { noiseFloorRms: noise };

test("holds exactly 10 seconds and preserves internal pauses and order after wrap", () => {
  const pcm = processor(4);
  const input = Array.from({ length: 40 }, (_, i) => i + 1);
  assert.deepEqual(pcm.render(input), block(0, 40));
  assert.deepEqual(pcm.render(null, 2), [0, 0]); // Missing input advances media time.
  assert.deepEqual(pcm.render([43]), [0]);
  pcm.message("release");
  assert.deepEqual(pcm.render([44, 45]), [4, 5]);
  assert.deepEqual(pcm.render(block(46, 40)), [...input.slice(5), 0, 0, 43, 44, 45]);
});

test("release drops an all-quiet hold, even if old speech was evicted", () => {
  const pcm = processor(1000, calibrated);
  pcm.render(block(speech));
  assert.deepEqual(play(pcm, repeat(1000, noise)), block(0, 10000));
  pcm.message("release");
  assert.deepEqual(pcm.render(block(speech)), float(block(speech)));
});

test("release keeps 150 ms before onset and preserves buffered pauses", () => {
  const pcm = processor(1000, calibrated);
  const heldSpeech = [...block(speech, 40), ...block(noise, 30), ...block(-speech, 30)];
  play(pcm, repeat(40, noise));
  pcm.render(heldSpeech.slice(0, 40));
  pcm.render(heldSpeech.slice(40, 70));
  pcm.render(heldSpeech.slice(70));
  pcm.message("release");
  const played = play(pcm, repeat(26, speech));
  assert.equal(played[0], 0); // Short join ramp affects only leading quiet.
  assert.deepEqual(played.slice(3, 150), float(block(noise, 147)));
  assert.deepEqual(played.slice(150, 250), float(heldSpeech));
  assert.deepEqual(played.slice(250), float(block(speech)));
});

test("keeps brief pauses, skips only after 200 ms of incoming quiet and goes direct", () => {
  const pcm = processor(1000, calibrated);
  const held = block(speech, 45);
  pcm.render(held);
  pcm.message("release");
  const incoming = [...repeat(10, noise), block(-speech), ...repeat(20, noise)];
  const rendered = play(pcm, incoming);
  const retained = [...held, ...incoming.flat()];
  assert.deepEqual(rendered, float(retained.slice(0, rendered.length)));
  assert.deepEqual(play(pcm, repeat(5, noise)), float(block(noise, 50)));
  assert.deepEqual(pcm.render([speech, 0, -speech]), float([speech, 0, -speech]));
  play(pcm, repeat(7, noise));
  assert.equal(pcm.telemetry.at(-1).prerollMs, 0);
});

test("speech resuming mid-drain is preserved and the quiet baseline splice is ramped", () => {
  const pcm = processor(1000, calibrated);
  const held = block(speech, 85);
  pcm.render(held);
  pcm.message("release");
  const pause = repeat(20, noise);
  const skipped = block(-noise);
  const onset = [...block(noise, 9), 0.045]; // Below RMS gate, but preserve the transient peak.
  const voiced = block(-speech);
  const played = play(pcm, [...pause, skipped, onset, voiced, ...pause]);
  const patchedOnset = onset.map((sample, i) => sample + (i < 3 ? 2 * Math.fround(noise) * (3 - i) / 3 : 0));
  const retained = [...held, ...pause.flat(), ...patchedOnset, ...voiced, ...pause.flat()];
  assert.deepEqual(played, float(retained.slice(0, played.length)));
});

test("monitor measures only scalars at 15–20 Hz and learns noise, not speech", () => {
  const pcm = processor(1000, { monitor: true });
  assert.deepEqual(play(pcm, repeat(100, noise)), block(0, 1000));
  assert.ok(pcm.telemetry.length >= 15 && pcm.telemetry.length <= 20);
  assert.deepEqual(Object.keys(pcm.telemetry.at(-1)), ["micRms", "noiseFloorRms", "quietThreshold", "prerollMs"]);
  play(pcm, repeat(2402, noise));
  const { noiseFloorRms, quietThreshold } = pcm.telemetry.at(-1);
  assert.ok(noiseFloorRms > 0.0048 && noiseFloorRms < noise);
  assert.ok(quietThreshold > noise && quietThreshold <= 0.03);
  play(pcm, repeat(300, speech));
  assert.equal(pcm.telemetry.at(-1).noiseFloorRms, noiseFloorRms);
  play(pcm, repeat(100, 0.001));
  assert.ok(pcm.telemetry.at(-1).noiseFloorRms < 0.0027);
});

test("standby discards queued audio and resume passes only fresh samples", () => {
  const pcm = processor();
  pcm.render([1, 2, 3]);
  pcm.message("release");
  assert.deepEqual(pcm.render([4, 5]), [1, 2]);
  pcm.message("pause");
  assert.deepEqual(pcm.render([6, 7]), [0, 0]);
  pcm.message({ noiseFloorRms: noise });
  pcm.message("release");
  assert.deepEqual(pcm.render([8, 0, 9]), [8, 0, 9]);
});
