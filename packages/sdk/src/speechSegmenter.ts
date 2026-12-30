/** 16 kHz PCM endpointing. Memory is bounded to 300 ms before speech.
 * 200 ms sustained speech rejects brief clicks; silence ends a turn.
 * Capture stays open, including while the response plays (browser AEC enabled).
 */

export const DEFAULT_SEGMENTER_SAMPLE_RATE = 16000;
export const DEFAULT_SEGMENTER_SILENCE_MS = 700;
export const DEFAULT_SEGMENTER_MAX_DURATION_MS = 30_000;
export const DEFAULT_SEGMENTER_RMS_THRESHOLD = 0.018;
export const DEFAULT_SEGMENTER_PRE_ROLL_MS = 300;
export const DEFAULT_SEGMENTER_ONSET_MS = 200;

export interface SpeechSegmenterOptions {
  /** Sample rate of pushed Int16 PCM frames in Hz. Default: 16000. */
  sampleRate?: number;
  /** Quiet duration after speech that ends an utterance in ms. Default: 700. */
  silenceMs?: number;
  /** Maximum uninterrupted utterance duration in ms. Default: 30000. */
  maxDurationMs?: number;
  /** Normalized RMS threshold (0..1) above which a frame counts as speech. Default: 0.018. */
  rmsThreshold?: number;
  /** Pre-roll buffer retained before onset in ms. Default: 300. */
  preRollMs?: number;
  /** Sustained speech duration required to trigger onset in ms. Default: 200. */
  onsetMs?: number;
}

export class SpeechSegmenter {
  private readonly preRollSamples: number;
  private readonly onsetSamples: number;
  private readonly silenceSamples: number;
  private readonly maxDurationSamples: number;
  private readonly rmsThreshold: number;
  private pre: Int16Array[] = [];
  private voiced = 0;
  private quiet = 0;
  private duration = 0;
  active = false;

  constructor(options: SpeechSegmenterOptions = {}) {
    const sampleRate = options.sampleRate ?? DEFAULT_SEGMENTER_SAMPLE_RATE;
    const silenceMs = options.silenceMs ?? DEFAULT_SEGMENTER_SILENCE_MS;
    const maxDurationMs = options.maxDurationMs ?? DEFAULT_SEGMENTER_MAX_DURATION_MS;
    const preRollMs = options.preRollMs ?? DEFAULT_SEGMENTER_PRE_ROLL_MS;
    const onsetMs = options.onsetMs ?? DEFAULT_SEGMENTER_ONSET_MS;

    this.preRollSamples = Math.round((sampleRate * preRollMs) / 1000);
    this.onsetSamples = Math.round((sampleRate * onsetMs) / 1000);
    this.silenceSamples = Math.round((sampleRate * silenceMs) / 1000);
    this.maxDurationSamples = Math.round((sampleRate * maxDurationMs) / 1000);
    this.rmsThreshold = options.rmsThreshold ?? DEFAULT_SEGMENTER_RMS_THRESHOLD;
  }

  reset(): void {
    this.pre = [];
    this.voiced = 0;
    this.quiet = 0;
    this.duration = 0;
    this.active = false;
  }

  push(
    pcm: Int16Array,
    start: () => void,
    send: (pcm: Int16Array) => void,
    end: () => void,
  ): void {
    const samples = pcm.length;
    if (samples === 0) return;
    let sumSq = 0;
    for (let i = 0; i < samples; i++) {
      const normalized = pcm[i] / 32768;
      sumSq += normalized * normalized;
    }
    const rms = Math.sqrt(sumSq / samples);
    const speech = rms >= this.rmsThreshold;
    if (!this.active) {
      this.pre.push(pcm.slice());
      let buffered = this.pre.reduce((n, p) => n + p.length, 0);
      while (buffered > this.preRollSamples && this.pre.length > 0) {
        const dropped = this.pre.shift();
        if (dropped) buffered -= dropped.length;
      }
      this.voiced = speech ? this.voiced + samples : 0;
      if (this.voiced < this.onsetSamples) return;
      this.active = true;
      this.quiet = 0;
      this.duration = 0;
      start();
      for (const frame of this.pre) send(frame);
      this.pre = [];
      return;
    }
    send(pcm);
    this.duration += samples;
    this.quiet = speech ? 0 : this.quiet + samples;
    if (this.quiet >= this.silenceSamples || this.duration >= this.maxDurationSamples) {
      this.reset();
      end();
    }
  }
}
