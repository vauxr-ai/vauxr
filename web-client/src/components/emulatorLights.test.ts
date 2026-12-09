import { VauxrState as S } from "@vauxr/sdk";
import { bootSeconds, flameTongue, gestureDuration, gestureLight, gestureLightingAllowed, gestureSamples, holdLight, holdProgress,
  lightBlend, pixelCount, samplePixel, sparkDepth, standbySeconds } from "./emulatorLights";

import { diffuserDepth } from "./emulatorGestureTexture";

const options = { mode: "standard" as const, boot: false, muted: false, reduced: false };
const at = (state: S, i: number, t: number, override = {}) =>
  samplePixel(state, i, t, 3, { ...options, ...override });

it("has twelve lenses, dark idle and off, with mute overriding active patterns", () => {
  expect(pixelCount).toBe(12);
  expect(at(S.IDLE, 3, 0)[1]).toBe(0);
  expect(at(S.DISCONNECTED, 3, 0, { muted: true })[1]).toBe(0);
  expect(at(S.SPEAKING, 3, 0, { muted: true })).toEqual([0, .24]);
});

it("sends a bright, bilateral pond ripple with a fading cyan-to-magenta wake", () => {
  const boot = { boot: true };
  expect(at(S.IDLE, 3, 0, boot)).toEqual([190, .9]);
  expect(at(S.IDLE, 4, 0, boot)[1]).toBe(0);
  expect(at(S.IDLE, 4, .21, boot)).toEqual(at(S.IDLE, 2, .21, boot));
  expect(at(S.IDLE, 4, .21, boot)[1]).toBeGreaterThan(.7);
  expect([0, .25, .53, .75].map(t => at(S.STANDBY, 3, t)[0]))
    .toEqual([190, 222, 269, expect.closeTo(304.2)]);
  expect(at(S.STANDBY, 3, .72)[1]).toBeGreaterThan(.28);
  expect(at(S.STANDBY, 9, .8)[1]).toBeGreaterThan(.8);
  for (const time of [bootSeconds, standbySeconds - .01]) {
    expect(Array.from({ length: pixelCount }, (_, i) => at(S.STANDBY, i, time)[1]))
      .toEqual(Array(pixelCount).fill(0));
  }
  expect(at(S.STANDBY, 3, standbySeconds)).toEqual([190, .9]);
});

it("moves listening hue and processing peaks while keeping Live hues fixed", () => {
  expect(at(S.LISTENING, 0, 0)).toEqual([0, .7]);
  expect(at(S.LISTENING, 0, 1)).toEqual([270, .7]);
  expect(at(S.LISTENING, 0, 4)).toEqual([0, .7]);
  const live = { mode: "live" };
  expect(at(S.LISTENING, 2, 0, live)[0]).toBe(at(S.LISTENING, 2, 1, live)[0]);
  expect(at(S.LISTENING, 2, 0, live)[1]).not.toBe(at(S.LISTENING, 2, 1, live)[1]);
  expect(at(S.PROCESSING, 1, 1 / 24)).toEqual([280, .7]);
});

it("uses bounded pulses, three error blinks, and steady reduced motion", () => {
  expect(at(S.SPEAKING, 0, .5)[1]).toBe(.25);
  expect(at(S.FOLLOW_UP, 0, 1)[1]).toBe(.3);
  expect([.1, .3, .5, .7, .9, 1.1, 1.3].map(t => at(S.ERROR, 0, t)[1] > 0))
    .toEqual([true, false, true, false, true, false, false]);
  expect(at(S.LISTENING, 0, 0, { reduced: true })).toEqual(at(S.LISTENING, 0, 1, { reduced: true }));
  expect(at(S.IDLE, 3, 0, { boot: true, reduced: true })[1]).toBe(0);
});

it.each([
  ["double_press", 3.6, 0],
  ["triple_press", 3.6, 2],
  ["long_press", 5.5, 0],
] as const)("samples spatial, animated %s light with a bounded envelope", (gesture, duration, dominant) => {
  expect(gestureDuration(gesture)).toBe(duration);
  const time = gesture === "long_press" ? 3 : .8;
  const bottom = gestureLight(gesture, time, Math.PI, .45);
  expect(bottom[3]).toBeGreaterThan(.12);
  expect(bottom[dominant]).toBeGreaterThan(bottom[dominant === 0 ? 2 : 0]);
  expect(gestureLight(gesture, time + .15, Math.PI, .45)).not.toEqual(bottom);
  expect(gestureLight(gesture, time, Math.PI / 2, .45)).not.toEqual(bottom);
  expect(gestureLight(gesture, 0, Math.PI, .45)[3]).toBe(0);
  expect(gestureLight(gesture, duration, Math.PI, .45)[3]).toBe(0);
});

it("shows hold progress only after 600 ms and places the bright arc clockwise from the top", () => {
  expect(holdProgress(599)).toBe(0);
  expect(holdProgress(600)).toBe(.6);
  expect(holdProgress(1200)).toBe(1);
  expect(holdLight(0, .3)[3]).toBe(0);
  expect(holdLight(.7, .5)[3]).toBeGreaterThan(holdLight(.7, .8)[3]);
  expect(holdLight(.7, 0)).toEqual(holdLight(.7, 1));
});

it("skips gesture and hold lighting on error, off, or reduced motion", () => {
  expect(gestureLightingAllowed(S.IDLE, false)).toBe(true);
  expect(gestureLightingAllowed(S.STANDBY, true)).toBe(false);
  expect(gestureLightingAllowed(S.ERROR, false)).toBe(false);
  expect(gestureLightingAllowed(S.DISCONNECTED, false)).toBe(false);
  expect(lightBlend(0)).toBe(0);
  expect(lightBlend(95)).toBeCloseTo(1 - 1 / Math.E);
  expect(1 - (1 - lightBlend(30)) * (1 - lightBlend(65))).toBeCloseTo(lightBlend(95));
});

it.each(["double_press", "triple_press"] as const)("keeps %s hot around the full outer rim and seamless at twelve o'clock", gesture => {
  expect(gestureSamples).toBe(48);
  for (const time of [.3, .72, 1.2, 2.5]) {
    for (let i = 0; i < gestureSamples; i++) {
      const angle = i / gestureSamples * Math.PI * 2;
      expect(gestureLight(gesture, time, angle, 0)[3]).toBeGreaterThan(.85);
    }
    for (const depth of [0, .25, .5, .75, 1]) {
      const before = gestureLight(gesture, time, -1e-8, depth);
      const after = gestureLight(gesture, time, Math.PI * 2 - 1e-8, depth);
      before.forEach((channel, i) => expect(channel).toBeCloseTo(after[i], 9));
    }
  }
});

it("sends flame crests and sparks toward push rather than the outer edge", () => {
  const peakTime = (depth: number) => {
    const times = Array.from({ length: 41 }, (_, i) => .3 + i / 100);
    return times.reduce((peak, t) => flameTongue(t, 0, depth) > flameTongue(peak, 0, depth) ? t : peak);
  };
  expect(peakTime(.5)).toBeGreaterThan(peakTime(.2) + .12);
  expect(sparkDepth(.25)).toBeLessThan(sparkDepth(.75));
  expect(sparkDepth(.95)).toBeGreaterThan(1);
  expect(diffuserDepth(108, 108, 14)).toBe(0);
  expect(diffuserDepth(101, 108, 14)).toBe(.5);
  expect(diffuserDepth(94, 108, 14)).toBe(1);
});
