import type { ConnectionState } from "./useWebSocket";

export function assistantStatus({
  connected,
  capturing,
  enrolling,
  waking = false,
  state,
  realtime,
  error,
  outputMuted,
  receiveOnly = false,
}: {
  connected: boolean;
  capturing: boolean;
  enrolling: boolean;
  waking?: boolean;
  state: ConnectionState;
  realtime: "stopped" | "connecting" | "mic-permission" | "listening" | "playback" | "standby" | "follow-up" | "speaking" | "processing";
  error?: string;
  outputMuted: boolean;
  receiveOnly?: boolean;
}) {
  let label: string;
  if (!connected && capturing) label = "Stopping voice";
  else if (error)
    label = `Connection failed · Mic ${capturing ? "active" : "off"}`;
  else if (enrolling || state === "connecting")
    label = `Connecting · Mic ${capturing ? "active" : "off"}`;
  else if (!connected) return "";
  else if (waking) label = "Waking voice engine...";
  else if (realtime === "mic-permission") return "";
  else if (realtime === "connecting") {
    if (!capturing && !receiveOnly) return "";
    label = capturing ? "You can start speaking" : "Preparing reply · Mic off";
  }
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
