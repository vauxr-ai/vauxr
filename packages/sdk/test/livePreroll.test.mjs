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

test("holds exactly 2.75 seconds, evicts oldest samples, preserves silence and crosses into live in order", () => {
  const pcm = processor();
  assert.deepEqual(pcm.render([1, 2, 3, 4, 0, 6, 7]), Array(7).fill(0));
  assert.deepEqual(pcm.render(null, 2), [0, 0]); // Missing input still advances audio time.
  assert.deepEqual(pcm.render([10, 11, 12, 13]), [0, 0, 0, 0]);
  pcm.message("release");
  assert.deepEqual(pcm.render([14, 15, 16, 17]), [3, 4, 0, 6]);
  assert.deepEqual(pcm.render([18, 19, 20, 21, 22, 23, 24, 25, 26]), [7, 0, 0, 10, 11, 12, 13, 14, 15]);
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
