import type { ConnectionState } from "./useWebSocket";

export function companionStatus({
  connected,
  capturing,
  enrolling,
  state,
  realtime,
  error,
  outputMuted,
  canSpeakWhileConnecting = true,
}: {
  connected: boolean;
  capturing: boolean;
  enrolling: boolean;
  state: ConnectionState;
  realtime: "stopped" | "connecting" | "listening" | "playback" | "standby" | "follow-up" | "speaking" | "processing";
  error?: string;
  outputMuted: boolean;
  canSpeakWhileConnecting?: boolean;
}) {
  let label: string;
  if (!connected && capturing) label = "Stopping voice";
  else if (error)
    label = `Connection failed · Mic ${capturing ? "active" : "off"}`;
  else if (enrolling || state === "connecting")
    label = `Connecting · Mic ${capturing ? "active" : "off"}`;
  else if (!connected) label = "Disconnected · Mic off";
  else if (realtime === "connecting") label = canSpeakWhileConnecting ? "You can start speaking" : "Connecting microphone";
  else if (realtime === "playback") label = "Live reply · Mic off";
  else if (realtime === "standby") label = "Standby · Voice input paused";
  else if (realtime === "processing") label = "Thinking";
  else if (realtime === "speaking") label = "Speaking";
  else if (realtime === "follow-up") label = "Listening for follow-up";
  else if (realtime === "listening") label = "Listening";
  else if (realtime === "stopped" && state === "processing") label = "Thinking";
  else if (realtime === "stopped" && state === "speaking") label = "Speaking";
  else if (capturing) label = "Listening";
  else return "Idle";
  return label + (outputMuted ? " · Output muted" : "");
}
