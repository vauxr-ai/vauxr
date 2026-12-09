import { VauxrState, type DeviceGesture, type VauxrMode } from "@vauxr/sdk";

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

export const longPressMs = 1000;
export const gestureSamples = 48;
export const gestureDepths = 7;
const clamp = (n: number) => Math.max(0, Math.min(1, n));
const fract = (n: number) => n - Math.floor(n);
const wave = (n: number) => .5 + .5 * Math.sin(n);
const gaussian = (n: number, width: number) => Math.exp(-((n / width) ** 2));
const seed = (n: number) => fract(Math.sin(n * 127.1 + 311.7) * 43758.5453);

export function gestureDuration(gesture: DeviceGesture) {
  return gesture === "long_press" ? 5.5 : 3.6;
}

export function gestureLightingAllowed(state: VauxrState, reduced: boolean) {
  return !reduced && state !== VauxrState.ERROR && state !== VauxrState.DISCONNECTED;
}

export function holdProgress(elapsedMs: number) {
  return elapsedMs < 600 ? 0 : clamp(elapsedMs / longPressMs);
}

export function lightBlend(deltaMs: number) {
  return 1 - Math.exp(-Math.max(0, deltaMs) / 95);
}

export type Light = readonly [r: number, g: number, b: number, alpha: number];
const dark: Light = [0, 0, 0, 0];

function hsv(hue: number, saturation: number, value: number): Light {
  const channel = (offset: number) =>
    1 - saturation + saturation * clamp(Math.abs(fract(hue + offset) * 6 - 3) - 1);
  return [channel(0), channel(2 / 3), channel(1 / 3), clamp(value)];
}

const embers = Array.from({ length: 9 }, (_, i) => {
  const angle = seed(i + 60) * turn;
  const speed = 2 + seed(i + 80) * 2.5;
  return [Math.cos(angle) * speed, Math.sin(angle) * speed] as const;
});
const sparks = Array.from({ length: 8 }, (_, i) =>
  [.65 + seed(i) * .35, seed(i + 7), seed(i + 13) * turn] as const);

export function sparkDepth(life: number) {
  return .32 + .74 * life;
}

export function flameTongue(t: number, angle: number, depth: number) {
  // The phase at each deeper row arrives later; all angular frequencies are integers.
  const drift = .24 * Math.sin(angle * 3 + t * 3 - depth * 3);
  return wave(angle * 9 - 12 * t + 8 * depth + drift) ** 5;
}

function radialFire(blue: boolean, t: number, angle: number, depth: number): Light {
  const base = (.89 + .09 * wave(angle * 7 + t * 11)) * gaussian(depth, .36);
  const reach = .59 + .14 * wave(angle * 4 - t * 6);
  const tongue = flameTongue(t, angle, depth) * clamp((reach - depth) * 4) * .86;
  let spark = 0;
  for (const [speed, offset, position] of sparks) {
    const life = fract(t * speed + offset);
    const age = clamp(life * 6) * (1 - life);
    const drift = .10 * Math.sin(life * 5 + position);
    const angularDistance = 2 * Math.sin((angle - position - drift) / 2);
    spark += gaussian(angularDistance, .095) * gaussian(depth - sparkDepth(life), .11) * age * .89;
  }
  const heat = clamp(base + tongue);
  return hsv(blue ? .63 - .11 * heat : .015 + .105 * heat, .95 - .42 * heat, heat + spark);
}

function emberNova(t: number, x: number, y: number): Light {
  const r = Math.hypot(x, y);
  // Light gathers at the center, then the expanding crest and falling embers reach the lens.
  const age = Math.max(0, t - 2);
  const charge = gaussian(r, 3.5) * clamp(t / 2) * (.55 + .22 * wave(t * 14));
  let value = charge * Math.exp(-age * 3);
  if (age > 0) {
    value += gaussian(r - age * 5, 1.1) * Math.exp(-age * .52);
    for (const [vx, vy] of embers) {
      value += gaussian(x - vx * age, .65) * gaussian(y - vy * age + age * age * 1.1, .75)
        * Math.exp(-age * .6) * .8;
    }
  }
  return hsv(.035 + .095 * clamp(value), .95 - .6 * clamp(value), value);
}

export function gestureLight(gesture: DeviceGesture, t: number, angle: number, depth: number): Light {
  const envelope = clamp(t * 6) * clamp((gestureDuration(gesture) - t) * 2);
  if (!envelope) return dark;
  const radius = 6.6 - 2 * depth;
  const [r, g, b, a] = gesture === "long_press"
    ? emberNova(t, radius * Math.sin(angle), radius * Math.cos(angle))
    : radialFire(gesture === "triple_press", t, angle, depth);
  return [r, g, b, a * envelope];
}

export function holdLight(progress: number, fraction: number): Light {
  if (!progress) return dark;
  const edge = clamp((progress - fraction) * gestureSamples + .5);
  // Keep the seam continuous at twelve o'clock.
  const seam = clamp((1 - fraction) * gestureSamples);
  return hsv(progress >= 1 ? .36 : .10, .85, .08 + .76 * Math.max(edge, 1 - seam));
}
