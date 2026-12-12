import type { AudioAdapter, AudioCue } from "@vauxr/sdk";
import { loadSoundEffects, saveSoundEffects, withSoundEffects } from "./soundEffects";

it("defaults on and persists either selection", () => {
  const data = new Map<string, string>();
  vi.stubGlobal("localStorage", { getItem: (key: string) => data.get(key), setItem: data.set.bind(data) });
  try {
    expect(loadSoundEffects()).toBe(true);
    saveSoundEffects(false);
    expect(loadSoundEffects()).toBe(false);
    saveSoundEffects(true);
    expect(loadSoundEffects()).toBe(true);
  } finally { vi.unstubAllGlobals(); }
});

it("suppresses only cue dispatch and leaves Pipeline PCM and output controls untouched", () => {
  const base = { cue: vi.fn(), queuePlayback: vi.fn(), setMuted: vi.fn(), setOutputVolume: vi.fn() };
  let enabled = false;
  const port = withSoundEffects(base as unknown as AudioAdapter, () => enabled);
  const cues: AudioCue[] = ["boot", "wake", "stop", "error", "goodbye", "double_press", "triple_press", "long_press"];
  cues.forEach(port.cue);
  expect(base.cue).not.toHaveBeenCalled();
  const pcm = new ArrayBuffer(10);
  port.queuePlayback(pcm);
  expect(base.queuePlayback).toHaveBeenCalledWith(pcm);
  expect(base.setMuted).not.toHaveBeenCalled();
  expect(base.setOutputVolume).not.toHaveBeenCalled();
  enabled = true;
  cues.forEach(port.cue);
  expect(base.cue.mock.calls.map(args => args[0])).toEqual(cues);
});

it("keeps the startup visual silent if effects are off or disabled while audio resumes", async () => {
  const preparePlayback = vi.fn();
  let finish!: () => void;
  const scheduleStartupChime = vi.fn((allowed: () => boolean) =>
    new Promise<number | null>(resolve => { finish = () => resolve(allowed() ? 123 : null); }));
  let enabled = false;
  const port = withSoundEffects({ preparePlayback, scheduleStartupChime } as unknown as AudioAdapter, () => enabled);
  port.preparePlayback("boot");
  expect(preparePlayback).toHaveBeenLastCalledWith(undefined);
  enabled = true;
  port.preparePlayback("boot");
  expect(preparePlayback).toHaveBeenLastCalledWith("boot");
  const pending = port.scheduleStartupChime!(() => true);
  enabled = false;
  finish();
  expect(await pending).toBeNull();
});
