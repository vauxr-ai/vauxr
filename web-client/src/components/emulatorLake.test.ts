import { lakeDistances, lakeDistance, lakeLight, standbySeconds } from "./emulatorLake";

it("measures true Euclidean distance across depth and the angular seam", () => {
  const field = lakeDistances(.45);
  expect(lakeDistance(field, 0, 0, 0)).toBeCloseTo(.225);
  expect(lakeDistance(field, 0, 23, 0)).toBeCloseTo(.225);
  expect(lakeDistance(field, 0, 11, 0)).toBeLessThan(.02);
  expect(lakeDistance(field, 63, 11, 0)).toBe(lakeDistance(field, 1, 11, 0));
  expect(lakeDistance(field, 2, 4, 1)).toBe(lakeDistance(field, 0, 4, 63));
  const chord = Math.hypot(1, .775);
  expect(lakeDistance(field, 16, 0, 0)).toBeCloseTo(chord);
});

it("lights a localized splash before sending separated crests outward", () => {
  expect(lakeLight(0, 0, false)[3]).toBe(1);
  expect(lakeLight(.6, 0, false)[3]).toBeLessThan(.001);
  const first = (.6 + .065) / 1.74;
  const trough = first + .18 / 1.74;
  const second = first + .36 / 1.74;
  expect(lakeLight(.6, first, false)[3]).toBeGreaterThan(.4);
  expect(lakeLight(.6, trough, false)[3]).toBeLessThan(.01);
  expect(lakeLight(.6, second, false)[3]).toBeGreaterThan(.15);
  expect(lakeLight(.6, second, false)[3]).toBeLessThan(lakeLight(.6, first, false)[3]);
});

it("dims standby, advances the palette, and finishes before the next drop", () => {
  const first = lakeLight(0, 0, false);
  const late = lakeLight(1.9, 1.26, false);
  expect(first[1]).toBeGreaterThan(first[0]);
  expect(late[0]).toBeGreaterThan(late[1]);
  expect(lakeLight(0, 0, true)[3]).toBeLessThan(first[3]);
  expect(lakeLight(1.9, 1.5, false)[3]).toBe(0);
  expect(standbySeconds).toBeGreaterThan(3);
  expect(standbySeconds).toBeLessThan(4);
});

it("adds a narrow blue-white sheen and eases the tail to zero", () => {
  const atLag = (lag: number) => lakeLight(1.74 * .4 - lag, .4, false);
  const crest = atLag(.065);
  const sheen = atLag(.065 - .60 * .36 / (2 * Math.PI));
  expect(sheen[0]).toBeGreaterThan(crest[0]);
  const near = lakeLight(1.98, 1.49, false)[3];
  const nearer = lakeLight(1.98, 1.495, false)[3];
  expect(near).toBeGreaterThan(0);
  expect(nearer).toBeLessThan(near / 2);
  expect(lakeLight(0, -.001, false)[3]).toBe(0);
});
