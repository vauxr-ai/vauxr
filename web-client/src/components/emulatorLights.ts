import { VauxrState, type VauxrMode } from "@vauxr/sdk";

export const pixelCount = 12;
export const bootSeconds = 1.5;
export const standbySeconds = 2.1;
const turn = Math.PI * 2;
const wrap = (n: number, period: number) => ((n % period) + period) % period;
const distance = (a: number, b: number) => {
  const half = pixelCount / 2;
  return Math.abs(wrap(a - b + half, pixelCount) - half);
};
const pulse = (t: number, period: number) => (1 + Math.cos(turn * t / period)) / 2;
export type Pixel = readonly [hue: number, intensity: number];

function ripple(i: number, t: number, origin: number): Pixel {
  const d = distance(i, origin);
  const age = t - d * .105;
  if (age < 0 || age >= .83) return [0, 0];
  // Each point blooms as the crest arrives, then carries its fading colored wake.
  // Distance on the circle sends the two fronts in opposite directions.
  const rise = Math.min(1, (age + (d === 0 ? .085 : 0)) / .085);
  const fade = 1 - Math.max(0, (age - .38) / .45);
  const hue = age < .25 ? 190 + 32 * (age / .25)
    : age < .53 ? 222 + 47 * ((age - .25) / .28)
    : 269 + 48 * ((age - .53) / .30);
  return [hue, (d === 0 ? .90 : .82) * Math.sin(rise * Math.PI / 2) * fade ** .8];
}

// Pure frame sampler: time and the ripple origin are supplied by the renderer.
export function samplePixel(state: VauxrState, i: number, t: number, origin: number,
  { mode, muted, boot, reduced }: { mode: VauxrMode; muted: boolean; boot: boolean; reduced: boolean }): Pixel {
  if (state === VauxrState.DISCONNECTED) return [0, 0];
  if (muted) return [0, .24];
  if (boot && !reduced) return ripple(i, t, origin);
  if (reduced) {
    const hues: Partial<Record<VauxrState, number>> = {
      connecting: 0, listening: mode === "live" ? 165 : 199, processing: 280,
      speaking: 211, follow_up: 28.235, standby: 224, announcing: 319, error: 0,
    };
    return [hues[state] ?? 0, state === VauxrState.IDLE ? 0 : .42];
  }
  switch (state) {
    case VauxrState.CONNECTING:
      return [0, .76 * Math.exp(-wrap(t / 2.2 * 12 - i, 12) / 1.6)];
    case VauxrState.LISTENING: {
      if (mode === "standard") return [wrap(i * 30 - t * 90, 360), .7];
      const angle = i * turn / 12;
      const wave = (Math.sin(angle - t * 4) + Math.sin(2 * angle + t * 5.6) + Math.sin(3 * angle - t * 7.3)) / 3;
      return [i * 30, (.6 + .4 * wave) * .7];
    }
    case VauxrState.STANDBY:
      return ripple(i, t % standbySeconds, origin);
    case VauxrState.PROCESSING: {
      const d = distance(i * 3, t * 72) / 3;
      return [280, .7 * Math.exp(-d * d / 1.4)];
    }
    case VauxrState.SPEAKING: return [211, .25 + .75 * pulse(t, 1)];
    case VauxrState.FOLLOW_UP: return [28.235, .30 + .70 * pulse(t, 2)];
    case VauxrState.ANNOUNCING: return [319, .22 + .46 * pulse(t, 3)];
    case VauxrState.ERROR: return [0, t < 1.2 && Math.floor(t / .2) % 2 === 0 ? .85 : 0];
    default: return [0, 0];
  }
}
