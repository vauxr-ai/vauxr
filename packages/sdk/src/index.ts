export { VauxrClient, VauxrState } from "./client.js";
export type { VauxrClientOptions, VauxrMode, DeviceGesture } from "./client.js";
export type { AudioAdapter, AudioCaptureOptions, AudioCue, WakeWordAdapter } from "./adapters.js";
export { createWebAudioAdapter } from "./createWebAudioAdapter.js";
export { createSocket } from "./createSocket.js";
export type { ConnectionState, LogEntry, UseWebSocketOpts } from "./createSocket.js";
export { createRealtime } from "./createRealtime.js";
export type { Control } from "./createRealtime.js";
export { observePlayback, realtimeDiagnostics } from "./realtimeDiagnostics.js";
