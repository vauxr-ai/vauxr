import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

function processor() {
  let Processor;
  runInNewContext(readFileSync(new URL("../dist/live-preroll.worklet.js", import.meta.url), "utf8"), {
    sampleRate: 4,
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
