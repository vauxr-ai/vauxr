export type AudioCue = "boot" | "wake" | "stop" | "error" | "goodbye" | "double_press" | "triple_press" | "long_press";

export interface AudioCaptureOptions {
  /** Signed 16-bit mono PCM at 16 kHz, one chunk at a time. */
  onPcmChunk?: (pcm: Int16Array) => void;
  onInputLevel?: (rms: number) => void;
}

/** Pipeline PCM and cue surface. Live media uses its own WebRTC peer. */
export interface AudioAdapter {
  configure(options: AudioCaptureOptions): void;
  startCapture(): Promise<void>;
  stopCapture(): void;
  preparePlayback(cue?: "boot"): void;
  /** Schedule the prewarmed cue and return its start in performance.now() time. */
  scheduleStartupChime?(canPlay: () => boolean): Promise<number | null>;
  queuePlayback(pcm: ArrayBuffer): void;
  resetPlayback(): void;
  playbackRemainingMs?(): number;
  stopPlayback(): void;
  setPlaybackRate(rate: number): void;
  setOutputVolume(volume: number): void;
  setMuted(muted: boolean): void;
  cue(kind: AudioCue): void;
}

/** An optional detector whose microphone lifetime is bounded by the supplied abort signal. */
export interface WakeWordAdapter {
  /** Resolve when armed or aborted. Reject startup failures; report later failures via onError.
   * Abort must release any microphone opened by the adapter and suppress further wake callbacks.
   */
  start(options: { signal: AbortSignal; onWake: () => void; onError: (error: Error) => void }): Promise<void>;
}
