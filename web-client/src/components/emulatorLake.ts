import { gestureDepths, gestureSamples } from "./emulatorFire";
import type { Light } from "./emulatorLights";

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

export function lakeLight(distance: number, time: number, standby: boolean): Light {
  if (time < 0 || time >= 1.5) return dark;
  const speed = 1.74;
  const lag = speed * time - distance;
  const crest = Math.max(0, (Math.cos((lag - .065) * turn / .36) + .13) / 1.13) ** 2;
  // The trailing wave train has true dark gaps; distance and time damp its crests.
  const ring = lag > 0 && lag < .86
    ? crest * Math.min(1, lag / .055) * (1 - lag / .86) * Math.exp(-distance * .48 - time * .51)
    : 0;
  const splash = Math.exp(-((distance / .12) ** 2) - time * 17);
  const end = Math.min(1, (1.5 - time) / .28);
  const age = Math.max(0, Math.min(3, time * 1.54 + Math.max(0, lag) * 1.5));
  const index = Math.min(2, Math.floor(age));
  const mix = age - index;
  const low = colors[index], high = colors[index + 1];
  return [low[0] + (high[0] - low[0]) * mix, low[1] + (high[1] - low[1]) * mix,
    low[2] + (high[2] - low[2]) * mix, Math.min(1, splash + ring) * end * (standby ? .69 : 1)];
}
