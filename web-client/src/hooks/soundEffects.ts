import type { AudioAdapter, WebAudioAdapter } from "@vauxr/sdk";
import { synthesizeCue } from "../audio/audioCues";

const BOOT_LEAD_SECONDS = .04;
const BOOT_RESUME_TIMEOUT_MS = 250;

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

function playBuffer(context: AudioContext, gain: AudioNode, buffer: AudioBuffer, start: number) {
  const source = context.createBufferSource();
  source.buffer = buffer;
  source.connect(gain);
  source.onended = () => source.disconnect();
  source.start(start);
}

export function withSoundEffects(audio: AudioAdapter, enabled: () => boolean): AudioAdapter {
  const playbackSession = typeof (audio as Partial<WebAudioAdapter>).playbackSession === "function"
    ? () => (audio as WebAudioAdapter).playbackSession()
    : undefined;
  let bootCtx: AudioContext | undefined;
  let bootBuffer: AudioBuffer | undefined;
  let bootBufferPromise: Promise<AudioBuffer> | undefined;

  const getBootBuffer = async (context: AudioContext): Promise<AudioBuffer> => {
    if (bootBuffer && bootCtx === context) return bootBuffer;
    if (!bootBufferPromise || bootCtx !== context) {
      bootCtx = context;
      bootBuffer = undefined;
      bootBufferPromise = import("../audio/startupChime")
        .then(({ STARTUP_CHIME_RATE, startupChimeSamples }) => {
          const pcm = startupChimeSamples();
          const buffer = context.createBuffer(1, pcm.length, STARTUP_CHIME_RATE);
          buffer.copyToChannel(pcm, 0);
          if (bootCtx === context) bootBuffer = buffer;
          return buffer;
        })
        .catch(err => {
          if (bootCtx === context) bootBufferPromise = undefined;
          throw err;
        });
    }
    return bootBufferPromise;
  };

  const scheduleStartupChime = async (canPlay: () => boolean): Promise<number | null> => {
    const allowed = () => enabled() && canPlay();
    if (!playbackSession) {
      return audio.scheduleStartupChime?.(allowed) ?? null;
    }
    if (!allowed()) return null;
    const session = playbackSession();
    const { context, gain } = session;
    const bufferPromise = getBootBuffer(context);
    if (context.state !== "running") {
      // Autoplay can leave resume() unresolved. Never replay a stale boot cue
      // when a later user gesture finally unlocks the context.
      let deadline: ReturnType<typeof setTimeout> | undefined;
      try {
        await Promise.race([
          session.resume(),
          new Promise<void>(resolve => { deadline = setTimeout(resolve, BOOT_RESUME_TIMEOUT_MS); }),
        ]);
      } finally { clearTimeout(deadline); }
    }
    const buffer = await bufferPromise;
    if (!session.isCurrent() || context.state !== "running" || !allowed()) return null;
    const start = context.currentTime + BOOT_LEAD_SECONDS;
    const now = performance.now();
    const stamp = context.getOutputTimestamp?.();
    // Use the device's output clock when available, not the JS dispatch time.
    const at = stamp?.performanceTime && stamp.contextTime !== undefined
      ? Math.max(now, stamp.performanceTime + (start - stamp.contextTime) * 1000)
      : now + BOOT_LEAD_SECONDS * 1000;
    playBuffer(context, gain, buffer, start);
    return at;
  };

  // Gate the shared UI/SDK cue port, not output gain, PCM queues, or Live media.
  return {
    ...audio,
    preparePlayback: kind => {
      const activeKind = enabled() ? kind : undefined;
      audio.preparePlayback(activeKind);
      if (activeKind === "boot" && playbackSession) {
        void getBootBuffer(playbackSession().context).catch(() => {});
      }
    },
    cue: kind => {
      if (!enabled()) return;
      if (!playbackSession) {
        audio.cue(kind);
        return;
      }
      if (kind === "boot") {
        void scheduleStartupChime(() => true).catch(() => {});
        return;
      }
      const session = playbackSession();
      const { context, gain } = session;
      const play = () => {
        if (!session.isCurrent() || context.state !== "running") return;
        const pcm = synthesizeCue(kind, context.sampleRate);
        const buffer = context.createBuffer(1, pcm.length, context.sampleRate);
        buffer.copyToChannel(pcm, 0);
        playBuffer(context, gain, buffer, context.currentTime);
      };
      if (context.state === "running") play();
      else void session.resume().then(play);
    },
    scheduleStartupChime,
  };
}
