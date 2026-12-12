import { createFire, fireLight, gestureSamples, gestureDepths } from "./emulatorFire";

const field = (fire: ReturnType<typeof createFire>) =>
  Array.from({length: gestureSamples * gestureDepths}, (_, i) =>
    fire.heatAt(i % gestureSamples, Math.floor(i / gestureSamples)));

it("replays an identical non-looping heat field for the same seed and fixed steps", () => {
  expect([gestureSamples, gestureDepths]).toEqual([64, 24]);
  const a = createFire(150), b = createFire(150), c = createFire(151);
  for (let i = 0; i < 70; i++) for (const fire of [a, b, c]) fire.step();
  expect(field(a)).toEqual(field(b));
  expect(field(a)).not.toEqual(field(c));
  const before = field(a);
  for (let i = 0; i < 60; i++) a.step();
  expect(field(a)).not.toEqual(before);
});

it("starts at the entire outer rim, transports inward, cools, and wraps both layers", () => {
  const fire = createFire(150);
  fire.step();
  expect(fire.heatAt(0, 0)).toBeGreaterThan(.8);
  expect(fire.heatAt(0, 12)).toBe(0);
  for (let i = 0; i < 85; i++) fire.step();
  const columns = Array.from({length: gestureSamples}, (_, i) => i);
  expect(Math.min(...columns.map(c => fire.heatAt(c, 0)))).toBeGreaterThan(.85);
  expect(Math.max(...columns.map(c => fire.heatAt(c, 12)))).toBeGreaterThan(.2);
  expect(Math.max(...columns.map(c => fire.heatAt(c, 23)))).toBeLessThan(.5);
  for (let r = 0; r < gestureDepths; r++) {
    expect(fire.heatAt(-1, r)).toBe(fire.heatAt(63, r));
    expect(fire.heatAt(64, r)).toBe(fire.heatAt(0, r));
    expect(fire.sparkAt(64, r)).toBe(fire.sparkAt(0, r));
  }
});

it("detaches and moves a seeded spark toward push, separate from heat", () => {
  const fire = createFire(2);
  const centroid = () => {
    let sum = 0, weight = 0;
    for (let r = 0; r < gestureDepths; r++) for (let c = 0; c < gestureSamples; c++) {
      const light = fire.sparkAt(c, r);
      sum += light * r;
      weight += light;
    }
    return sum / weight;
  };
  fire.step();
  const start = centroid();
  expect(start).toBeCloseTo(9.607);
  expect(fire.heatAt(0, Math.floor(start))).toBe(0);
  fire.step();
  expect(centroid() - start).toBeCloseTo(.459);
});

it("keeps fixed time steps across normal frame schedules and bounds catchup", () => {
  const a = createFire(99), b = createFire(99);
  for (let i = 0; i <= 60; i++) a.advance(i / 60);
  for (let i = 0; i <= 30; i++) b.advance(i / 30);
  expect(field(a)).toEqual(field(b));
  const delayed = createFire(99), four = createFire(99);
  delayed.advance(200);
  for (let i = 0; i < 4; i++) four.step();
  expect(field(delayed)).toEqual(field(four));
});

it("uses distinct warm and blue RGB ramps with the same duration envelope", () => {
  const fire = createFire(150);
  for (let i = 0; i < 60; i++) fire.step();
  const warm = fireLight(fire, false, 1, 0, 0);
  const blue = fireLight(fire, true, .5, 0, 0);
  expect(warm[0]).toBeGreaterThan(warm[2]);
  expect(blue[2]).toBeGreaterThan(blue[0]);
  expect(blue[3]).toBeCloseTo(warm[3] / 2);
  expect(fireLight(fire, false, 0, 0, 0)[3]).toBe(0);
});
