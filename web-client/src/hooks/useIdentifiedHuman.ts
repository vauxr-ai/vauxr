import { useCallback, useEffect, useRef, useState } from "react";
import {
  createIdentifiedHumanTracker,
  parseIdentifiedHumanControl,
  type IdentifiedHuman,
  type IdentifiedHumanControlMessage,
} from "@vauxr/sdk";

export { parseIdentifiedHumanControl };

export function useIdentifiedHuman({
  isConnected,
  realtimeState,
  deviceId,
}: {
  isConnected: boolean;
  realtimeState: string;
  deviceId: string;
}) {
  const [tracker] = useState(createIdentifiedHumanTracker);
  const [state, setState] = useState(() => tracker.snapshot());
  const prevRealtimeStateRef = useRef(realtimeState);

  useEffect(() => tracker.subscribe(setState), [tracker]);

  const clear = useCallback(() => {
    tracker.clear();
  }, [tracker]);

  const handleControl = useCallback(
    (message: IdentifiedHumanControlMessage): boolean => tracker.handleControl(message),
    [tracker],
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

  const visible = isConnected && realtimeState !== "standby";
  const visibleHuman: IdentifiedHuman | null = visible ? state.human : null;
  const visibleActiveHumans: IdentifiedHuman[] = visible ? state.activeHumans : [];

  return { human: visibleHuman, activeHumans: visibleActiveHumans, handleControl, clear };
}
