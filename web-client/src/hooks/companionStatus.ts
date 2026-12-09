import type { ConnectionState } from "./useWebSocket";

export function companionStatus({
  connected,
  capturing,
  enrolling,
  state,
  realtime,
  error,
  outputMuted,
  wakeArmed = false,
}: {
  connected: boolean;
  capturing: boolean;
  enrolling: boolean;
  state: ConnectionState;
  realtime: "stopped" | "connecting" | "listening" | "playback" | "standby" | "follow-up" | "speaking";
  error?: string;
  outputMuted: boolean;
  wakeArmed?: boolean;
}) {
  let label: string;
  if (!connected && capturing) label = "Stopping voice";
  else if (error)
    label = `Connection failed · Mic ${capturing ? "active" : "off"}`;
  else if (enrolling || state === "connecting")
    label = `Connecting · Mic ${capturing ? "active" : "off"}`;
  else if (!connected) label = "Disconnected · Mic off";
  else if (realtime === "connecting") label = "Starting live voice";
  else if (realtime === "playback") label = "Live reply · Mic off";
  else if (realtime === "standby") label = "Standby · Voice input paused";
  else if (realtime === "speaking") label = "Speaking";
  else if (realtime === "follow-up") label = "Listening for follow-up";
  else if (realtime === "listening") label = "Listening";
  else if (realtime === "stopped" && state === "processing") label = "Thinking";
  else if (realtime === "stopped" && state === "speaking") label = "Speaking";
  else if (capturing) label = "Listening";
  else label = wakeArmed ? "Ready · On-device wake active" : "Ready · Mic off";
  return label + (outputMuted ? " · Output muted" : "");
}
