import assert from "node:assert/strict";
import test from "node:test";
import { SpeechSegmenter } from "../dist/index.js";

test("SpeechSegmenter bounds pre-roll, rejects clicks, and endpoints successive utterances", () => {
  const detector = new SpeechSegmenter();
  let starts = 0;
  let sends = 0;
  let ends = 0;
  const start = () => { starts++; };
  const send = () => { sends++; };
  const end = () => { ends++; };
  const silence = new Int16Array(1600);
  const speech = new Int16Array(1600).fill(2000);
  const push = (pcm) => detector.push(pcm, start, send, end);

  for (let i = 0; i < 200; i++) push(silence);
  push(speech);
  push(silence);
  assert.equal(starts, 0);

  push(speech);
  push(speech);
  assert.equal(starts, 1);
  assert.equal(sends, 3);

  for (let i = 0; i < 7; i++) push(silence);
  assert.equal(ends, 1);

  push(speech);
  push(speech);
  assert.equal(starts, 2);

  detector.reset();
  push(silence);
  assert.equal(detector.active, false);
});

test("SpeechSegmenter caps uninterrupted speech at default 30 seconds", () => {
  const detector = new SpeechSegmenter();
  let ends = 0;
  const speech = new Int16Array(1600).fill(2000);
  for (let i = 0; i < 302; i++) {
    detector.push(speech, () => {}, () => {}, () => { ends++; });
  }
  assert.equal(ends, 1);
});

test("SpeechSegmenter honors custom silenceMs, maxDurationMs, and rmsThreshold", () => {
  const detector = new SpeechSegmenter({
    silenceMs: 300,
    maxDurationMs: 1000,
    rmsThreshold: 0.1,
  });
  let starts = 0;
  let ends = 0;
  const start = () => { starts++; };
  const send = () => {};
  const end = () => { ends++; };
  const lowSpeech = new Int16Array(1600).fill(2000); // rms ~0.061 < 0.1
  const loudSpeech = new Int16Array(1600).fill(5000); // rms ~0.152 >= 0.1
  const silence = new Int16Array(1600);

  // Below custom RMS threshold: does not trigger onset.
  detector.push(lowSpeech, start, send, end);
  detector.push(lowSpeech, start, send, end);
  assert.equal(starts, 0);

  // Above threshold: starts after 200ms (2 frames), stops after 300ms (3 frames).
  detector.push(loudSpeech, start, send, end);
  detector.push(loudSpeech, start, send, end);
  assert.equal(starts, 1);
  detector.push(silence, start, send, end);
  detector.push(silence, start, send, end);
  assert.equal(ends, 0);
  detector.push(silence, start, send, end);
  assert.equal(ends, 1);

  // Max duration 1000ms (10 frames after onset).
  detector.push(loudSpeech, start, send, end);
  detector.push(loudSpeech, start, send, end);
  for (let i = 0; i < 10; i++) detector.push(loudSpeech, start, send, end);
  assert.equal(ends, 2);
});
