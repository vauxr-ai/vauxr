import { createHash } from "node:crypto";
import { createWebAudioAdapter } from "@vauxr/sdk";
import { withSoundEffects } from "../hooks/soundEffects";
import { synthesizeCue } from "./audioCues";

it("feedback timing has 140 ms tones, silent 40 ms gaps, and clickless edges", () => {
  const rate = 48000;
  for (const [cue, notes] of [["stop", 2], ["goodbye", 2], ["double_press", 2], ["triple_press", 3], ["long_press", 4]] as const) {
    const pcm = synthesizeCue(cue, rate);
    expect(pcm).toHaveLength(6720 * notes + 1920 * (notes - 1));
    for (let i = 0; i < notes; i++) {
      const start = i * 8640;
      expect(pcm[start] === 0).toBe(true);
      expect(pcm[start + 6719] === 0).toBe(true);
      expect(pcm.slice(start + 6720, start + 8640).every(value => value === 0)).toBe(true);
    }
  }
  expect(synthesizeCue("stop", rate)).toEqual(synthesizeCue("goodbye", rate));
  const goodbye = synthesizeCue("goodbye", rate);
  expect(Math.abs(goodbye[900] - .18 * Math.sin(2 * Math.PI * 660 * 900 / rate))).toBeLessThan(1e-7);
  expect(Math.abs(goodbye[8640 + 900] - .18 * Math.sin(2 * Math.PI * 440 * 900 / rate))).toBeLessThan(1e-7);
});

it("boot plays the exact canonical 1.5-second startup PCM at its native rate", async () => {
  const start = vi.fn();
  const copyToChannel = vi.fn();
  const createBuffer = vi.fn(() => ({ copyToChannel }));
  vi.stubGlobal("AudioContext", class {
    sampleRate = 48000;
    currentTime = 3;
    state = "running";
    createGain() { return { gain: {}, connect() {} }; }
    createBuffer = createBuffer;
    createBufferSource() { return { start, connect() {} }; }
  });
  try {
    const audio = withSoundEffects(createWebAudioAdapter(), () => true);
    audio.preparePlayback("boot");
    expect(start).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(createBuffer).toHaveBeenCalledWith(1, 24000, 16000));
    const before = performance.now();
    const at = await audio.scheduleStartupChime!(() => true);
    expect(at).not.toBeNull();
    expect(at!).toBeGreaterThanOrEqual(before + 40);
    expect(at!).toBeLessThanOrEqual(performance.now() + 40);
    expect(start).toHaveBeenCalledWith(3.04);
    expect(createBuffer).toHaveBeenCalledTimes(1);
    const [samples, channel] = copyToChannel.mock.calls[0];
    expect(channel).toBe(0);
    expect(samples).toHaveLength(24000);
    expect(samples.some((value: number) => value !== 0)).toBe(true);
    const pcm = Buffer.alloc(samples.length * 2);
    samples.forEach((sample: number, i: number) => pcm.writeInt16LE(sample * 32768, i * 2));
    expect(createHash("sha256").update(pcm).digest("hex")).toBe(
      "14b66a8e42e4fb2c2b9099227631d012d79eb32f0f98b8f557be8dac5e0c4e10",
    );
  } finally {
    vi.unstubAllGlobals();
  }
});

it("boot waits for resume, shares the Power gesture's resume, and uses the output clock", async () => {
  const start = vi.fn();
  let unlock!: () => void;
  let context: any;
  const resume = vi.fn(() => new Promise<void>(resolve => { unlock = resolve; }));
  const outputTime = performance.now();
  vi.stubGlobal("AudioContext", class {
    constructor() { context = this; }
    state = "suspended";
    currentTime = 3;
    resume = resume;
    createGain() { return { gain: {}, connect() {} }; }
    createBuffer() { return { copyToChannel() {} }; }
    createBufferSource() { return { start, connect() {} }; }
    getOutputTimestamp() { return { contextTime: 2.98, performanceTime: outputTime }; }
  });
  try {
    const audio = withSoundEffects(createWebAudioAdapter(), () => true);
    audio.preparePlayback("boot");
    const pending = audio.scheduleStartupChime!(() => true);
    expect(resume).toHaveBeenCalledTimes(1);
    expect(start).not.toHaveBeenCalled();
    context.state = "running";
    unlock();
    expect(Math.abs((await pending)! - (outputTime + 60))).toBeLessThan(.001);
    expect(start).toHaveBeenCalledWith(3.04);

    context.state = "suspended";
    let wanted = true;
    const cancelled = audio.scheduleStartupChime!(() => wanted);
    wanted = false;
    context.state = "running";
    unlock();
    expect(await cancelled).toBeNull();
    expect(start).toHaveBeenCalledTimes(1);

    context.state = "suspended";
    const blocked = audio.scheduleStartupChime!(() => true);
    expect(await blocked).toBeNull();
    context.state = "running";
    unlock();
    await Promise.resolve();
    expect(start).toHaveBeenCalledTimes(1);
  } finally {
    vi.unstubAllGlobals();
  }
});
