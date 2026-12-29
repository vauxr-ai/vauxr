import { useEffect, useState } from "react";
import { createMicHistory, type MicTelemetry } from "@vauxr/sdk";

export { MIC_HISTORY_MS, createMicHistory } from "@vauxr/sdk";
export type { MicHistory } from "@vauxr/sdk";

type WatchMic = (listener: (sample: MicTelemetry | undefined) => void) => () => void;

export function useMicHistory(watchMic: WatchMic) {
  // Own the short in-memory history at the app, outside the conditional pane.
  const [history] = useState(createMicHistory);
  useEffect(() => watchMic(history.record), [history, watchMic]);
  return history;
}
