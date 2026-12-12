import { synthesizeCue } from "./audioCues.js";
import { STARTUP_CHIME_RATE, startupChimeSamples } from "./startupChime.js";
import { ref } from "./observable.js";
import type { AudioAdapter, AudioCaptureOptions, AudioCue } from "./adapters.js";

const MIC_SAMPLE_RATE = 16000;
const DEFAULT_PLAYBACK_SAMPLE_RATE = 22050;
const BOOT_LEAD_SECONDS = .04;
const BOOT_RESUME_TIMEOUT_MS = 250;
const CHUNK_SAMPLES = 1600; // ~100ms at 16kHz

// Ship the worklet as a standalone script: it runs in its own audio realm.
const WORKLET_URL = new URL("./pcm-capture.worklet.js", import.meta.url).href;

/** Own capture attempts separately from playback scheduling.
 * Stopping capture invalidates late permission/worklet completions; callers
 * must stop playback separately when abandoning a response.
 */
export function createWebAudioAdapter(arg: ((pcm: Int16Array) => void) | AudioCaptureOptions = {}, workletUrl = WORKLET_URL): AudioAdapter {
  // Backwards-compatible: callers may pass a bare onPcmChunk function.
  const opts: AudioCaptureOptions =
    typeof arg === "function" ? { onPcmChunk: arg } : arg;
  let callbacks = opts;

  // Each attempt owns its resources, including those delivered after cancellation.
  const captureRef = ref<{ dispose: () => void } | null>(null);

  // Playback owns its own clock and gain; stopping capture must not cut off the reply.
  const playCtxRef = ref<AudioContext | null>(null);
  const playRateRef = ref(DEFAULT_PLAYBACK_SAMPLE_RATE);
  const nextStartRef = ref(0);
  const gainNodeRef = ref<GainNode | null>(null);
  const volumeRef = ref(1);
  const mutedRef = ref(false);
  let bootBuffer: AudioBuffer | undefined;
  let resumePending: Promise<void> | undefined;

  const stopCapture = () => {
    const capture = captureRef.current;
    captureRef.current = null;
    capture?.dispose();
    callbacks.onInputLevel?.(0);
  };

  const startCapture = async () => {
    stopCapture();
    const ctx = new AudioContext({ sampleRate: MIC_SAMPLE_RATE });
    let stream: MediaStream | undefined;
    let workletNode: AudioWorkletNode | undefined;
    let source: MediaStreamAudioSourceNode | undefined;
    let closed = false;
    const attempt = {
      dispose: () => {
        if (workletNode) workletNode.port.onmessage = null;
        workletNode?.disconnect();
        source?.disconnect();
        stream?.getTracks().forEach((track) => track.stop());
        stream = undefined;
        if (!closed) {
          closed = true;
          void ctx.close();
        }
      },
    };
    captureRef.current = attempt;
    const checkCurrent = () => {
      if (captureRef.current !== attempt) {
        throw new DOMException("Capture cancelled", "AbortError");
      }
    };
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          sampleRate: MIC_SAMPLE_RATE,
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
        },
      });
      checkCurrent();
      await ctx.audioWorklet.addModule(workletUrl);
      checkCurrent();
      workletNode = new AudioWorkletNode(ctx, "pcm-capture", {
        processorOptions: { chunkSize: CHUNK_SAMPLES },
      });
      workletNode.port.onmessage = (ev: MessageEvent) => {
        if (captureRef.current !== attempt) return;
        const float32: Float32Array = ev.data;
        let sumSq = 0;
        const int16 = new Int16Array(float32.length);
        for (let i = 0; i < float32.length; i++) {
          const s = Math.max(-1, Math.min(1, float32[i]));
          int16[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
          sumSq += s * s;
        }
        callbacks.onPcmChunk?.(int16);
        if (callbacks.onInputLevel) {
          const rms = Math.sqrt(sumSq / float32.length);
          callbacks.onInputLevel(rms);
        }
      };

      source = ctx.createMediaStreamSource(stream);
      source.connect(workletNode);
      // Don't connect worklet to destination — we don't want to hear ourselves.
    } catch (error) {
      attempt.dispose();
      if (captureRef.current === attempt) captureRef.current = null;
      throw error;
    }
  };

  const setPlaybackRate = (rate: number) => {
    if (rate === playRateRef.current) return;
    playRateRef.current = rate;
  };

  const ensurePlayCtx = () => {
    if (!playCtxRef.current || playCtxRef.current.state === "closed") {
      bootBuffer = undefined;
      resumePending = undefined;
      const ctx = new AudioContext();
      const gain = ctx.createGain();
      gain.gain.value = mutedRef.current ? 0 : volumeRef.current;
      gain.connect(ctx.destination);
      playCtxRef.current = ctx;
      gainNodeRef.current = gain;
    }
    return playCtxRef.current;
  };

  const resetPlayback = () => {
    nextStartRef.current = 0;
  };

  const stopPlayback = () => {
    nextStartRef.current = 0;
    if (playCtxRef.current && playCtxRef.current.state !== "closed") {
      playCtxRef.current.close();
    }
    playCtxRef.current = null;
    gainNodeRef.current = null;
    bootBuffer = undefined;
    resumePending = undefined;
  };

  const setOutputVolume = (value: number) => {
    const v = Math.max(0, Math.min(1, value));
    volumeRef.current = v;
    if (gainNodeRef.current && !mutedRef.current) {
      gainNodeRef.current.gain.value = v;
    }
  };

  const setMuted = (muted: boolean) => {
    mutedRef.current = muted;
    if (gainNodeRef.current) {
      gainNodeRef.current.gain.value = muted ? 0 : volumeRef.current;
    }
  };

  const queuePlayback = (pcmBytes: ArrayBuffer) => {
      const ctx = ensurePlayCtx();
      const gain = gainNodeRef.current!;
      const int16 = new Int16Array(pcmBytes);
      const float32 = new Float32Array(int16.length);
      for (let i = 0; i < int16.length; i++) {
        float32[i] = int16[i] / 32768;
      }

      const buf = ctx.createBuffer(1, float32.length, playRateRef.current);
      buf.copyToChannel(float32, 0);

      const source = ctx.createBufferSource();
      source.buffer = buf;
      source.connect(gain);

      const now = ctx.currentTime;
      const start = Math.max(now, nextStartRef.current);
      source.start(start);
      nextStartRef.current = start + buf.duration;
    };

  function resume(ctx: AudioContext) {
    if (ctx.state === "running") return Promise.resolve();
    if (!resumePending) {
      const pending = ctx.resume().catch(() => {}).finally(() => {
        if (resumePending === pending) resumePending = undefined;
      });
      resumePending = pending;
    }
    return resumePending;
  }

  function getBootBuffer(ctx: AudioContext) {
    if (!bootBuffer) {
      const pcm = startupChimeSamples();
      bootBuffer = ctx.createBuffer(1, pcm.length, STARTUP_CHIME_RATE);
      bootBuffer.copyToChannel(pcm, 0);
    }
    return bootBuffer;
  }

  function preparePlayback(kind?: "boot") {
    const ctx = ensurePlayCtx();
    void resume(ctx);
    // Copy the canonical PCM during the Power gesture, not on the hello frame.
    if (kind === "boot") getBootBuffer(ctx);
  }

  function playBuffer(ctx: AudioContext, buffer: AudioBuffer, start: number) {
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(gainNodeRef.current!);
    source.onended = () => source.disconnect();
    source.start(start);
  }

  async function scheduleStartupChime(canPlay: () => boolean): Promise<number | null> {
    if (!canPlay()) return null;
    const ctx = ensurePlayCtx();
    const buffer = getBootBuffer(ctx);
    if (ctx.state !== "running") {
      // Autoplay can leave resume() unresolved. Never replay a stale boot cue
      // when a later user gesture finally unlocks the context.
      let deadline: ReturnType<typeof setTimeout> | undefined;
      try {
        await Promise.race([
          resume(ctx),
          new Promise<void>(resolve => { deadline = setTimeout(resolve, BOOT_RESUME_TIMEOUT_MS); }),
        ]);
      } finally { clearTimeout(deadline); }
    }
    if (playCtxRef.current !== ctx || ctx.state !== "running" || !canPlay()) return null;
    const start = ctx.currentTime + BOOT_LEAD_SECONDS;
    const now = performance.now();
    const stamp = ctx.getOutputTimestamp?.();
    // Use the device's output clock when available, not the JS dispatch time.
    const at = stamp?.performanceTime && stamp.contextTime !== undefined
      ? Math.max(now, stamp.performanceTime + (start - stamp.contextTime) * 1000)
      : now + BOOT_LEAD_SECONDS * 1000;
    playBuffer(ctx, buffer, start);
    return at;
  }

  function cue(kind: AudioCue) {
    if (kind === "boot") { void scheduleStartupChime(() => true).catch(() => {}); return; }
    const ctx = ensurePlayCtx();
    const play = () => {
      if (playCtxRef.current !== ctx || ctx.state !== "running") return;
      const pcm = synthesizeCue(kind, ctx.sampleRate);
      const buffer = ctx.createBuffer(1, pcm.length, ctx.sampleRate);
      buffer.copyToChannel(pcm, 0);
      playBuffer(ctx, buffer, ctx.currentTime);
    };
    if (ctx.state === "running") play();
    else void resume(ctx).then(play);
  }

  return {
    configure(next) { callbacks = next; },
    preparePlayback,
    scheduleStartupChime,
    cue,
    startCapture,
    stopCapture,
    queuePlayback,
    resetPlayback,
    playbackRemainingMs() {
      return playCtxRef.current ? Math.max(0, (nextStartRef.current - playCtxRef.current.currentTime) * 1000) : 0;
    },
    stopPlayback,
    setPlaybackRate,
    setOutputVolume,
    setMuted,
  };
}
