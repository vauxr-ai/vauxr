import type { AudioCue } from "./adapters.js";

const feedback = {
  wake: [587, 784],
  stop: [660, 440],
  goodbye: [660, 440],
  double_press: [880, 880],
  triple_press: [880, 880, 880],
  long_press: [1046.5, 784, 523.25, 392],
  error: [294, 220],
} satisfies Record<Exclude<AudioCue, "boot">, number[]>;

const sine = (phase: number) => Math.sin(phase);
// Soften both edges before the silent gap to avoid a click at a nonzero sample.
const edge = (t: number, length: number) => Math.max(0, Math.min(1, t / .01, (length - t) / .01));

export function synthesizeCue(kind: Exclude<AudioCue, "boot">, rate: number): Float32Array<ArrayBuffer> {
  const frequencies = feedback[kind];
  const tone = Math.round(.14 * rate);
  const gap = Math.round(.04 * rate);
  const pcm = new Float32Array(tone * frequencies.length + gap * (frequencies.length - 1));
  const bell = kind !== "stop" && kind !== "goodbye";
  frequencies.forEach((hz, note) => {
    const start = note * (tone + gap);
    for (let i = 0; i < tone; i++) {
      const t = i / rate;
      const phase = 2 * Math.PI * hz * t;
      const wave = bell ? .8 * sine(phase) + .2 * sine(2.76 * phase) : sine(phase);
      pcm[start + i] = .18 * edge(t, (tone - 1) / rate) * (bell ? Math.exp(-5 * t / .14) : 1) * wave;
    }
  });
  return pcm;
}
