import type { VauxrMode } from "@vauxr/sdk";

const speechMode = { pipeline: "standard", live: "realtime" } as const;

export function toSpeechMode(mode: VauxrMode) {
  return speechMode[mode];
}

export function fromSpeechMode(mode: unknown): VauxrMode | undefined {
  return mode === speechMode.pipeline ? "pipeline" : mode === speechMode.live ? "live" : undefined;
}

export type BrowserVoice = {
  transport: "websocket" | "webrtc";
  mode: VauxrMode;
  // Remember the WebSocket preference while WebRTC requires hands-free.
  interaction: "hold" | "toggle";
};

export type BrowserVoiceChange = { [K in keyof BrowserVoice]: Pick<BrowserVoice, K> }[keyof BrowserVoice];

export const DEFAULT_VOICE: BrowserVoice = { transport: "websocket", mode: "pipeline", interaction: "toggle" };

export function readBrowserVoice(deviceId: string): BrowserVoice {
  return {
    ...DEFAULT_VOICE,
    transport: localStorage.getItem(`vauxr-transport-${deviceId}`) === "webrtc" ? "webrtc" : "websocket",
    interaction: localStorage.getItem(`vauxr-talk-${deviceId}`) === "hold" ? "hold" : "toggle",
  };
}

export function changeBrowserVoice(current: BrowserVoice, change: BrowserVoiceChange): BrowserVoice {
  if ("interaction" in change && current.transport === "webrtc") return current;
  const next = { ...current, ...change };
  if (next.mode === "live") next.transport = "webrtc";
  return next.mode === current.mode && next.transport === current.transport &&
    next.interaction === current.interaction ? current : next;
}
