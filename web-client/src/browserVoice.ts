import type { VauxrMode } from "@vauxr/sdk";

const speechMode = { pipeline: "standard", live: "realtime" } as const;

export function toSpeechMode(mode: VauxrMode) {
  return speechMode[mode];
}

export function fromSpeechMode(mode: unknown): VauxrMode | undefined {
  if (mode === "pipeline" || mode === "live") return mode;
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

// The management API retains older clients' mode values. Normalize only mode
// fields; "realtime" can also be a provider kind or a transport field.
function translateSpeechFields<T extends object>(fields: T, convert: (mode: unknown) => unknown): T {
  const next = { ...fields } as Record<string, unknown>;
  for (const key of ["mode", "default_mode"]) {
    if (key in next) next[key] = convert(next[key]);
  }
  for (const key of ["integration_modes", "available_modes", "enabled_modes"]) {
    if (Array.isArray(next[key])) next[key] = next[key].map(convert);
  }
  return next as T;
}

export function encodeSpeechPatch(patch: object): object {
  return translateSpeechFields(patch, mode =>
    mode === "pipeline" || mode === "live" ? toSpeechMode(mode) : mode);
}

export function decodeSpeechView<T extends {
  defaults: object;
  overrides: object;
  policy?: object;
  voice?: object;
}>(view: T): T {
  const decode = (mode: unknown) => fromSpeechMode(mode) ?? mode;
  return {
    ...view,
    defaults: translateSpeechFields(view.defaults, decode),
    overrides: translateSpeechFields(view.overrides, decode),
    ...(view.policy && { policy: translateSpeechFields(view.policy, decode) }),
    ...(view.voice && { voice: translateSpeechFields(view.voice, decode) }),
  };
}
