import { gestureDepths, gestureSamples } from "./emulatorFire";
import { bootSeconds, type Light } from "./emulatorLights";

const turn = Math.PI * 2;
export const standbySeconds = 3.55;
const colors = [[.09, 1, .88], [.11, .65, 1], [.36, .27, 1], [.94, .21, .82]];
const dark: Light = [0, 0, 0, 0];

export function lakeDistances(channelFraction: number) {
  const source = 1 - channelFraction / 2;
  const cosines = Array.from({length: gestureSamples}, (_, c) => Math.cos(c / gestureSamples * turn));
  return Float32Array.from({ length: gestureDepths * gestureSamples }, (_, i) => {
    const radius = 1 - channelFraction * Math.floor(i / gestureSamples) / (gestureDepths - 1);
    const cosine = cosines[i % gestureSamples];
    return Math.sqrt((radius - source) ** 2 + 2 * radius * source * (1 - cosine));
  });
}

export function lakeDistance(distances: Float32Array, column: number, row: number, origin: number) {
  return distances[row * gestureSamples + ((column - origin) & (gestureSamples - 1))];
}

const smooth = (x: number) => {
  const t = Math.max(0, Math.min(1, x));
  return t * t * (3 - 2 * t);
};

export function lakeLight(distance: number, time: number, standby: boolean): Light {
  if (time < 0 || time >= bootSeconds) return dark;
  const lag = 1.74 * time - distance;
  const phase = (lag - .065) * turn / .36;
  const height = Math.cos(phase);
  // Broad crests read as water; a narrow highlight on the forward slope
  // suggests refracted light without filling in the trough between waves.
  const crest = Math.max(0, height) ** 2;
  const focus = Math.max(0, Math.cos(phase + .60)) ** 18;
  const energy = smooth(lag / .055) * (1 - smooth(lag / .86)) *
    Math.exp(-distance * .53 - time * .70);
  const splash = Math.exp(-((distance / .105) ** 2) - time * 18);
  const end = smooth((bootSeconds - time) / .34);
  const age = Math.max(0, Math.min(3, time * 1.54 + Math.max(0, lag) * 1.5));
  const index = Math.min(2, Math.floor(age));
  const mix = age - index;
  const low = colors[index], high = colors[index + 1];
  const sheen = .45 * focus * smooth(energy * 3);
  const refract = (channel: number, highlight: number) => {
    const water = low[channel] + (high[channel] - low[channel]) * mix;
    return water + (highlight - water) * sheen;
  };
  return [refract(0, .87), refract(1, .97), refract(2, 1),
    Math.min(1, splash + energy * (crest * .93 + focus * .44)) * end * (standby ? .69 : 1)];
}
