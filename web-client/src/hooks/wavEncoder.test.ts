import { describe, expect, it } from "vitest";
import {
  ENROLL_SAMPLE_RATE,
  downsampleTo16k,
  encodePcm16ToWavBase64,
  encodeWavBytes,
} from "./wavEncoder";

describe("wavEncoder", () => {
  it("downsamples 48kHz audio to 16kHz", () => {
    const input = new Float32Array(4800).fill(0.5);
    const out = downsampleTo16k(input, 48000);
    expect(out.length).toBe(1600);
    expect(out[0]).toBeCloseTo(0.5, 4);
  });

  it("encodes valid 16kHz mono PCM16 WAV header and base64 payload", () => {
    const samples = new Float32Array(1600);
    for (let i = 0; i < samples.length; i++) {
      samples[i] = Math.sin((2 * Math.PI * 440 * i) / ENROLL_SAMPLE_RATE);
    }
    const bytes = encodeWavBytes(samples, ENROLL_SAMPLE_RATE);
    expect(bytes.byteLength).toBe(44 + 1600 * 2);
    const header = String.fromCharCode(...bytes.slice(0, 4));
    const wave = String.fromCharCode(...bytes.slice(8, 12));
    expect(header).toBe("RIFF");
    expect(wave).toBe("WAVE");

    const view = new DataView(bytes.buffer);
    expect(view.getUint16(22, true)).toBe(1); // mono
    expect(view.getUint32(24, true)).toBe(16000);
    expect(view.getUint16(34, true)).toBe(16);

    const b64 = encodePcm16ToWavBase64(samples, ENROLL_SAMPLE_RATE);
    expect(b64.length).toBeGreaterThan(100);
    expect(atob(b64).slice(0, 4)).toBe("RIFF");
  });
});
