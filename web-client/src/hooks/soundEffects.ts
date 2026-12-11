import type { AudioAdapter } from "@vauxr/sdk";

const key = "vauxr.browser.soundEffects";

export function loadSoundEffects() {
  try { return localStorage.getItem(key) !== "off"; } catch { return true; }
}

export function saveSoundEffects(enabled: boolean) {
  try { localStorage.setItem(key, enabled ? "on" : "off"); } catch { /* Keep the in-memory preference. */ }
}

const startupChimeKey = "vauxr.browser.startupChime";
let startupChime = true;

export function loadStartupChime() {
  try { return localStorage.getItem(startupChimeKey) !== "off"; } catch { return startupChime; }
}

export function saveStartupChime(enabled: boolean) {
  startupChime = enabled;
  try { localStorage.setItem(startupChimeKey, enabled ? "on" : "off"); } catch { /* Keep the in-memory preference. */ }
}

export function withSoundEffects(audio: AudioAdapter, enabled: () => boolean): AudioAdapter {
  // Gate the shared UI/SDK cue port, not output gain, PCM queues, or Live media.
  return {
    ...audio,
    preparePlayback: kind => audio.preparePlayback(enabled() ? kind : undefined),
    cue: kind => { if (enabled()) audio.cue(kind); },
    scheduleStartupChime: canPlay => audio.scheduleStartupChime?.(() => enabled() && canPlay()) ?? Promise.resolve(null),
  };
}
