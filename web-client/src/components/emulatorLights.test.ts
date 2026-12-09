import { VauxrState as S } from "@vauxr/sdk";
import { pixelCount, samplePixel } from "./emulatorLights";

const options = { mode: "standard" as const, boot: false, muted: false, reduced: false };
const at = (state: S, i: number, t: number, override = {}) =>
  samplePixel(state, i, t, 3, { ...options, ...override });

it("has twelve lenses, dark idle and off, with mute overriding active patterns", () => {
  expect(pixelCount).toBe(12);
  expect(at(S.IDLE, 3, 0)[1]).toBe(0);
  expect(at(S.DISCONNECTED, 3, 0, { muted: true })[1]).toBe(0);
  expect(at(S.SPEAKING, 3, 0, { muted: true })).toEqual([0, .24]);
});

it("starts a boot ripple at one lens and keeps standby dark between ripples", () => {
  expect(at(S.IDLE, 3, 0, { boot: true })[1]).toBeCloseTo(.95);
  expect(at(S.IDLE, 4, 0, { boot: true })[1]).toBe(0);
  expect(at(S.IDLE, 4, .21, { boot: true })[1]).toBeCloseTo(.22);
  expect(at(S.STANDBY, 3, 1.7)[1]).toBe(0);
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
