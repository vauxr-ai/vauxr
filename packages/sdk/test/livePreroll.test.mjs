import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

function processor(sampleRate = 4) {
  let Processor;
  runInNewContext(readFileSync(new URL("../dist/live-preroll.worklet.js", import.meta.url), "utf8"), {
    sampleRate,
    AudioWorkletProcessor: class { port = {}; },
    registerProcessor: (_, impl) => { Processor = impl; },
  });
  const impl = new Processor();
  return {
    message: data => impl.port.onmessage({ data }),
    render(input, size = input.length) {
      const output = new Float32Array(size);
      impl.process(input ? [[Float32Array.from(input)]] : [[]], [[output]]);
      return [...output];
    },
  };
}

test("holds exactly 10 seconds, evicts oldest samples, and preserves silence and order into live", () => {
  const pcm = processor();
  const input = Array.from({ length: 40 }, (_, i) => i + 1);
  assert.deepEqual(pcm.render(input), Array(40).fill(0));
  assert.deepEqual(pcm.render(null, 2), [0, 0]); // Missing input still advances audio time.
  assert.deepEqual(pcm.render([43]), [0]);
  pcm.message("release");
  assert.deepEqual(pcm.render([44, 45]), [4, 5]);
  assert.deepEqual(pcm.render(Array(40).fill(46)), [...input.slice(5), 0, 0, 43, 44, 45]);
});

test("standby discards queued audio and resume passes only fresh samples", () => {
  const pcm = processor();
  pcm.render([1, 2, 3]);
  pcm.message("release");
  assert.deepEqual(pcm.render([4, 5]), [1, 2]);
  pcm.message("pause");
  assert.deepEqual(pcm.render([6, 7]), [0, 0]);
  pcm.message("release");
  assert.deepEqual(pcm.render([8, 0, 9]), [8, 0, 9]);
});

const block = (sample, length = 20) => Array(length).fill(sample);
const floatPcm = samples => [...Float32Array.from(samples)];

test("drains only on sustained incoming silence, preserves short pauses, and goes direct mid-block", () => {
  const pcm = processor(1000);
  const held = [...block(0.25), ...block(0), ...block(-0.25, 5)];
  assert.deepEqual(pcm.render(held), block(0, held.length));
  pcm.message("release");

  const incoming = [
    ...Array.from({ length: 5 }, () => block(0)),
    block(0.5),
    ...Array.from({ length: 10 }, () => block(0)),
  ];
  const played = incoming.flatMap(samples => pcm.render(samples));
  const retained = [...held, ...incoming.flat()];
  assert.deepEqual(played, retained.slice(0, played.length));

  // The remaining FIFO is 45 samples. Another 60 silent samples drain it;
  // the last 15 come directly from the current block.
  const nearZero = block(0.0005, 20);
  assert.deepEqual(pcm.render(nearZero), block(0));
  assert.deepEqual(pcm.render(nearZero), block(0));
  assert.deepEqual(pcm.render(nearZero), floatPcm([...block(0, 5), ...nearZero.slice(5)]));
  assert.deepEqual(pcm.render([0.25, 0, -0.25]), [0.25, 0, -0.25]);
});

test("preserves a quiet onset and speech that resumes mid-drain in FIFO order", () => {
  const pcm = processor(1000);
  const held = block(0.125, 85);
  pcm.render(held);
  pcm.message("release");
  const pause = Array.from({ length: 10 }, () => block(0));
  const skipped = block(0.0005);
  // Below the RMS threshold but above the peak threshold.
  const onset = [...block(0, 19), 0.004];
  const softSpeech = block(0.002); // Above RMS but below peak.
  const speech = block(-0.25);
  const incoming = [...pause, skipped, onset, softSpeech, speech, ...pause];
  const played = incoming.flatMap(samples => pcm.render(samples));
  const retained = [...held, ...pause.flat(), ...onset, ...softSpeech, ...speech, ...pause.flat()];
  assert.deepEqual(played, floatPcm(retained.slice(0, played.length)));
  assert.ok(played.includes(Math.fround(0.004)));
  assert.ok(played.includes(-0.25));
});
