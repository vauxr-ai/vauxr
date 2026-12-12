import { useCallback, useEffect, useRef, useState } from "react";
import type { IdentifiedHuman } from "./useHumans";

export const HUMAN_STICKY_TTL_MS = 180_000;

export function parseIdentifiedHumanControl(message: {
  type: string;
  human?: unknown;
}): { matched: boolean; human: IdentifiedHuman | null } {
  if (message.type !== "human.identified") {
    return { matched: false, human: null };
  }
  const hum = message.human;
  if (
    hum &&
    typeof hum === "object" &&
    typeof (hum as { id?: unknown }).id === "string" &&
    typeof (hum as { name?: unknown }).name === "string"
  ) {
    return { matched: true, human: hum as IdentifiedHuman };
  }
  return { matched: true, human: null };
}

export function useIdentifiedHuman({
  isConnected,
  realtimeState,
  deviceId,
  ttlMs = HUMAN_STICKY_TTL_MS,
}: {
  isConnected: boolean;
  realtimeState: string;
  deviceId: string;
  ttlMs?: number;
}) {
  const [human, setHuman] = useState<IdentifiedHuman | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const prevRealtimeStateRef = useRef(realtimeState);

  const cancelTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const clear = useCallback(() => {
    cancelTimer();
    setHuman(null);
  }, [cancelTimer]);

  const handleControl = useCallback(
    (message: { type: string; human?: unknown }): boolean => {
      const parsed = parseIdentifiedHumanControl(message);
      if (!parsed.matched) return false;
      cancelTimer();
      if (parsed.human) {
        setHuman(parsed.human);
        timerRef.current = setTimeout(() => {
          timerRef.current = null;
          setHuman(null);
        }, ttlMs);
      } else {
        setHuman(null);
      }
      return true;
    },
    [cancelTimer, ttlMs],
  );

  // Clear when device changes
  useEffect(() => {
    clear();
  }, [deviceId, clear]);

  // Clear on disconnect, standby, or when an active WebRTC session stops
  useEffect(() => {
    const prev = prevRealtimeStateRef.current;
    prevRealtimeStateRef.current = realtimeState;
    const endedActiveRtc =
      prev !== "stopped" && prev !== "standby" && realtimeState === "stopped";
    if (!isConnected || realtimeState === "standby" || endedActiveRtc) {
      clear();
    }
  }, [isConnected, realtimeState, clear]);

  // Cancel timer on unmount
  useEffect(() => {
    return () => {
      cancelTimer();
    };
  }, [cancelTimer]);

  const visibleHuman =
    isConnected && realtimeState !== "standby" ? human : null;

  return { human: visibleHuman, handleControl, clear };
}
