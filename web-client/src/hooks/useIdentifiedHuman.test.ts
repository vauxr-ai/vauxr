import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HUMAN_STICKY_TTL_MS, useIdentifiedHuman } from "./useIdentifiedHuman";

const ALEX = {
  id: "hum_1",
  name: "Alex",
  confidence: 0.88,
  sticky: false,
};

describe("useIdentifiedHuman", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("sets human on human.identified and expires automatically after 180s", () => {
    const { result } = renderHook(() =>
      useIdentifiedHuman({
        isConnected: true,
        realtimeState: "listening",
        deviceId: "dev-1",
      }),
    );

    act(() => {
      expect(
        result.current.handleControl({
          type: "human.identified",
          human: ALEX,
        }),
      ).toBe(true);
    });
    expect(result.current.human).toEqual(ALEX);

    act(() => {
      vi.advanceTimersByTime(HUMAN_STICKY_TTL_MS - 1);
    });
    expect(result.current.human).toEqual(ALEX);

    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current.human).toBeNull();
  });

  it("resets the 180s timer when another human.identified event arrives", () => {
    const { result } = renderHook(() =>
      useIdentifiedHuman({
        isConnected: true,
        realtimeState: "listening",
        deviceId: "dev-1",
      }),
    );

    act(() => {
      result.current.handleControl({ type: "human.identified", human: ALEX });
    });

    act(() => {
      vi.advanceTimersByTime(120_000);
    });
    expect(result.current.human).toEqual(ALEX);

    // Refresh resets 180s window
    act(() => {
      result.current.handleControl({ type: "human.identified", human: ALEX });
    });

    act(() => {
      vi.advanceTimersByTime(120_000);
    });
    expect(result.current.human).toEqual(ALEX);

    act(() => {
      vi.advanceTimersByTime(60_000);
    });
    expect(result.current.human).toBeNull();
  });

  it("clears immediately on unknown control event, disconnect, standby, or ending WebRTC session", () => {
    type Props = { isConnected: boolean; realtimeState: string; deviceId: string };
    const { result, rerender } = renderHook(
      (props: Props) => useIdentifiedHuman(props),
      {
        initialProps: {
          isConnected: true,
          realtimeState: "listening",
          deviceId: "dev-1",
        },
      },
    );

    // 1. Server sends human: "unknown"
    act(() => {
      result.current.handleControl({ type: "human.identified", human: ALEX });
    });
    expect(result.current.human).toEqual(ALEX);
    act(() => {
      result.current.handleControl({ type: "human.identified", human: "unknown" });
    });
    expect(result.current.human).toBeNull();

    // 2. Entering standby clears human
    act(() => {
      result.current.handleControl({ type: "human.identified", human: ALEX });
    });
    expect(result.current.human).toEqual(ALEX);
    rerender({ isConnected: true, realtimeState: "standby", deviceId: "dev-1" });
    expect(result.current.human).toBeNull();

    // 3. Disconnect clears human
    rerender({ isConnected: true, realtimeState: "listening", deviceId: "dev-1" });
    act(() => {
      result.current.handleControl({ type: "human.identified", human: ALEX });
    });
    expect(result.current.human).toEqual(ALEX);
    rerender({ isConnected: false, realtimeState: "listening", deviceId: "dev-1" });
    expect(result.current.human).toBeNull();

    // 4. Ending an active WebRTC session (listening -> stopped) clears human
    rerender({ isConnected: true, realtimeState: "listening", deviceId: "dev-1" });
    act(() => {
      result.current.handleControl({ type: "human.identified", human: ALEX });
    });
    expect(result.current.human).toEqual(ALEX);
    rerender({ isConnected: true, realtimeState: "stopped", deviceId: "dev-1" });
    expect(result.current.human).toBeNull();

    // 5. WebSocket Pipeline mode (realtimeState stays "stopped") does NOT prematurely clear
    act(() => {
      result.current.handleControl({ type: "human.identified", human: ALEX });
    });
    expect(result.current.human).toEqual(ALEX);
  });
});
