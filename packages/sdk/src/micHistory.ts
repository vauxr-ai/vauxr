import type { MicTelemetry } from "./livePreroll.js";

export const MIC_HISTORY_MS = 7500;
const MAX_POINTS = 256; // Bounded even if a suspended tab receives a burst.

export interface MicHistoryPoint {
  at: number;
  sample: MicTelemetry | undefined;
}

export interface MicHistorySnapshot {
  at: number;
  current: MicTelemetry | undefined;
  points: MicHistoryPoint[];
}

export interface MicHistory {
  record(sample: MicTelemetry | undefined): void;
  snapshot(): MicHistorySnapshot;
  subscribe(listener: () => void): () => void;
}

export function createMicHistory(now = () => performance.now()): MicHistory {
  const points: MicHistoryPoint[] = [];
  const listeners = new Set<() => void>();
  let current: MicTelemetry | undefined;
  const prune = (at: number) => {
    while (points.length && (points[0].at < at - MIC_HISTORY_MS || points.length > MAX_POINTS)) {
      points.shift();
    }
  };
  return {
    record(sample: MicTelemetry | undefined) {
      // Record an unavailable boundary once; never invent readings or bridge
      // a trace across mute, standby, disconnect or a capture replacement.
      if (!sample && !current) return;
      const at = now();
      current = sample;
      points.push({ at, sample });
      prune(at);
      listeners.forEach((listener) => listener());
    },
    snapshot() {
      const at = now();
      prune(at);
      return { at, current, points };
    },
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}
