export type BrowserVoice = {
  transport: "websocket" | "webrtc";
  mode: "standard" | "realtime";
  // Remember the WebSocket preference while WebRTC requires hands-free.
  interaction: "hold" | "toggle";
};

export type BrowserVoiceChange = { [K in keyof BrowserVoice]: Pick<BrowserVoice, K> }[keyof BrowserVoice];

export const DEFAULT_VOICE: BrowserVoice = { transport: "websocket", mode: "standard", interaction: "toggle" };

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
  if (next.mode === "realtime") next.transport = "webrtc";
  return next.mode === current.mode && next.transport === current.transport &&
    next.interaction === current.interaction ? current : next;
}
