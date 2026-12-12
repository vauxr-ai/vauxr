import { act, renderHook } from "@testing-library/react";
import type { MicTelemetry } from "@vauxr/sdk";
import { MIC_HISTORY_MS, useMicHistory } from "./micHistory";

test("records while the pane is absent; gaps preserve old history until it ages out", () => {
  let now = 100;
  const time = vi.spyOn(performance, "now").mockImplementation(() => now);
  let report!: (sample: MicTelemetry | undefined) => void;
  const dispose = vi.fn();
  const watch = (listener: typeof report) => { report = listener; return dispose; };
  const { result, unmount } = renderHook(() => useMicHistory(watch));
  const meter = { micRms: .005, noiseFloorRms: .004, quietThreshold: .01, prerollMs: 0, prerollState: "idle" } as const;
  try {
    for (const sample of [
      meter, undefined, { ...meter, prerollMs: 80, prerollState: "filling" },
      { ...meter, prerollMs: 60, prerollState: "draining" }, undefined, meter, undefined, undefined,
    ] as const) {
      now += 60;
      act(() => report(sample));
    }
    expect(result.current.snapshot().points.map(point => point.sample?.prerollState))
      .toEqual(["idle", undefined, "filling", "draining", undefined, "idle", undefined]);
    expect(result.current.snapshot().current).toBeUndefined();
    now += MIC_HISTORY_MS + 1;
    expect(result.current.snapshot().points).toHaveLength(0);
    unmount();
    expect(dispose).toHaveBeenCalledOnce();
  } finally {
    time.mockRestore();
  }
});
