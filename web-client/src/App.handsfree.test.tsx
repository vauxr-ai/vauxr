import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import App from "./App";

const mocks = vi.hoisted(() => ({
  pcm: undefined as undefined | ((pcm: Int16Array) => void),
  control: {} as any,
  audio: { startCapture: vi.fn(), stopCapture: vi.fn(), stopPlayback: vi.fn(), setOutputVolume: vi.fn(), setMuted: vi.fn(), queuePlayback: vi.fn(), setPlaybackRate: vi.fn(), resetPlayback: vi.fn() },
  ws: { state: "connected", connect: vi.fn(), disconnect: vi.fn(), sendVoiceStart: vi.fn(), sendAudioFrame: vi.fn(), sendJson: vi.fn(), sendText: vi.fn(), setState: vi.fn(), addLog: vi.fn(), log: [] },
  request: vi.fn(),
  startRealtime: vi.fn(async () => {}),
}));
vi.mock("./auth/OwnerGate", () => ({ default: ({ children }: any) => children }));
vi.mock("./auth/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("./auth/api")>(),
  ownerFetch: (...args: any[]) => mocks.request(...args),
}));
vi.mock("./hooks/useAudio", () => ({ browserAudio: () => mocks.audio, useAudio: (opts: any) => { mocks.pcm = opts.onPcmChunk; return mocks.audio; } }));
vi.mock("./hooks/useWebSocket", () => ({ useWebSocket: (opts: any) => { mocks.control = opts; return mocks.ws; } }));
vi.mock("./hooks/useRealtime", async (importOriginal) => {
  const { useRealtime } = await importOriginal<typeof import("./hooks/useRealtime")>();
  return { useRealtime: (...args: Parameters<typeof useRealtime>) =>
    ({ ...useRealtime(...args), start: mocks.startRealtime }) };
});
vi.mock("./components/Layout", () => ({ default: ({ main, talk }: any) => <>{main}{talk}</> }));
vi.mock("./components/ResizableSplit", () => ({ default: ({ top }: any) => top }));
vi.mock("./components/AccessPanel", () => ({ default: () => null }));
vi.mock("./components/ConfigPanel", () => ({ default: ({ onConnect }: any) => <button onClick={() => onConnect("ws://localhost/device", "opaque-id", "credential")}>Connect</button> }));

beforeEach(() => {
  vi.clearAllMocks();
  mocks.ws.state = "connected";
  mocks.audio.startCapture.mockResolvedValue(undefined);
  mocks.request.mockImplementation(async (path: string) => ({ ok: true, json: async () => path === "/api/agents" ? [] : ({ voice: { mode: "standard" } }) }));
  // The hook is mocked, but the shared client still constructs its own socket.
  // Do not let a real connection failure race this test's simulated transport.
  vi.stubGlobal("WebSocket", class { close() {} });
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("localStorage", { getItem: () => null, setItem: vi.fn() });
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: vi.fn() } });
});
async function setup() {
  const view = render(<App />);
  fireEvent.click(screen.getByText("Connect"));
  const handsFree = await screen.findByRole("button", { name: "Hands-Free" });
  await waitFor(() => expect(handsFree).toBeEnabled());
  if (handsFree.getAttribute("aria-pressed") !== "true") fireEvent.click(handsFree);
  await waitFor(() => expect(screen.getByRole("button", { name: "Action: Wake device" })).toBeEnabled());
  return view;
}
function chunks(value: number, count: number) {
  act(() => { for (let i = 0; i < count; i++) mocks.pcm!(new Int16Array(1600).fill(value)); });
}
it("ignores ambient mic noise while awaiting a Standard WS reply before audio.start", async () => {
  await setup();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Action: Wake device" })); });
  chunks(2000, 2);
  expect(mocks.ws.sendVoiceStart).toHaveBeenCalledTimes(1);
  act(() => mocks.control.onReady());
  chunks(0, 7);
  expect(mocks.ws.sendJson).toHaveBeenCalledWith({ type: "voice.end" });

  // While awaiting the agent response (before onAudioStart), ambient noise must
  // not abort the in-flight turn or emit a second voice.start / voice.end.
  const voiceEndCalls = mocks.ws.sendJson.mock.calls.filter(([m]: any) => m?.type === "voice.end").length;
  chunks(2000, 3);
  chunks(0, 7);
  expect(mocks.ws.sendVoiceStart).toHaveBeenCalledTimes(1);
  expect(mocks.ws.sendJson.mock.calls.filter(([m]: any) => m?.type === "voice.end")).toHaveLength(voiceEndCalls);

  // Once playback starts, barge-in works again.
  act(() => { mocks.control.onAudioStart(16000); mocks.control.onAudioFrame(new ArrayBuffer(3200)); });
  expect(mocks.audio.queuePlayback).toHaveBeenCalledTimes(1);
  chunks(2000, 2);
  expect(mocks.ws.sendVoiceStart).toHaveBeenCalledTimes(2);
});
it("segments successive turns, closes playback on barge-in and suppresses stale response PCM", async () => {
  await setup();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Action: Wake device" })); });
  chunks(0, 30);
  expect(mocks.ws.sendVoiceStart).not.toHaveBeenCalled();
  chunks(2000, 2);
  expect(mocks.ws.sendVoiceStart).toHaveBeenCalledTimes(1);
  act(() => mocks.control.onReady());
  chunks(0, 7);
  expect(mocks.ws.sendJson).toHaveBeenCalledWith({ type: "voice.end" });
  act(() => { mocks.control.onAudioStart(16000); mocks.control.onAudioFrame(new ArrayBuffer(3200)); });
  expect(mocks.audio.queuePlayback).toHaveBeenCalledTimes(1);
  const stops = mocks.audio.stopPlayback.mock.calls.length;
  chunks(2000, 2);
  expect(mocks.ws.sendVoiceStart).toHaveBeenCalledTimes(2);
  expect(mocks.audio.stopPlayback).toHaveBeenCalledTimes(stops + 1);
  act(() => { mocks.control.onAudioStart(16000); mocks.control.onAudioFrame(new ArrayBuffer(3200)); });
  expect(mocks.audio.queuePlayback).toHaveBeenCalledTimes(1);
  expect(mocks.audio.startCapture).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: /Action: (Stop listening|Stop reply)/ }));
  const frames = mocks.ws.sendAudioFrame.mock.calls.length;
  chunks(2000, 4);
  expect(mocks.ws.sendAudioFrame).toHaveBeenCalledTimes(frames);
  expect(mocks.ws.sendJson).toHaveBeenLastCalledWith({ type: "abort" });
});
it.each(["mode", "disconnect", "logout", "stop"])("cancels permission acquisition on %s without starting a late turn", async reason => {
  const view = await setup();
  let resolve!: () => void;
  mocks.audio.startCapture.mockImplementationOnce(() => new Promise<void>(yes => { resolve = yes; }));
  fireEvent.click(screen.getByRole("button", { name: "Action: Wake device" }));
  await act(async () => {
    if (reason === "mode") fireEvent.click(screen.getByRole("radio", { name: "Live" }));
    if (reason === "disconnect") { mocks.ws.state = "disconnected"; view.rerender(<App />); }
    if (reason === "logout") window.dispatchEvent(new Event("voice-stop"));
    if (reason === "stop") fireEvent.click(screen.getByRole("button", { name: /Action: (Stop listening|Stop reply)/ }));
  });
  await act(async () => resolve());
  chunks(2000, 3);
  expect(mocks.ws.sendVoiceStart).not.toHaveBeenCalled();
  expect(mocks.ws.sendAudioFrame).not.toHaveBeenCalled();
});
it("patches only mode and leaves the selected mode unchanged on API failure", async () => {
  await setup();
  mocks.request.mockResolvedValueOnce({ ok: false });
  fireEvent.click(screen.getByRole("radio", { name: "Live" }));
  await screen.findByRole("alert");
  expect(screen.getByRole("button", { name: "Hands-Free" })).toHaveAttribute("aria-pressed", "true");
  expect(JSON.parse(mocks.request.mock.calls.at(-1)![1].body)).toEqual({ mode: "realtime" });
});

function responseAudio() {
  act(() => {
    mocks.control.onAudioStart(16000);
    mocks.control.onAudioFrame(new ArrayBuffer(3200));
    mocks.control.onAudioEnd(true);
  });
}
async function respond() {
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Action: Wake device" })); });
  chunks(2000, 2);
  act(() => mocks.control.onReady());
  chunks(0, 7);
  act(() => { mocks.control.onAudioStart(16000); mocks.control.onAudioFrame(new ArrayBuffer(3200)); });
}
it.each(["stop", "mode", "interrupt"])("%s cancels a response and rejects stale start/frame/end", async reason => {
  const view = await setup();
  await respond();
  if (reason === "interrupt") { mocks.ws.state = "speaking"; view.rerender(<App />); }
  await act(async () => {
    if (reason === "stop") fireEvent.click(screen.getByRole("button", { name: /Action: (Stop listening|Stop reply)/ }));
    if (reason === "mode") fireEvent.click(screen.getByRole("radio", { name: "Live" }));
    if (reason === "interrupt") fireEvent.click(screen.getByRole("button", { name: "Action: Stop reply" }));
  });
  expect(mocks.ws.sendJson).toHaveBeenLastCalledWith({ type: "abort" });
  const frames = mocks.audio.queuePlayback.mock.calls.length;
  const resets = mocks.audio.resetPlayback.mock.calls.length;
  responseAudio();
  expect(mocks.audio.queuePlayback).toHaveBeenCalledTimes(frames);
  expect(mocks.audio.resetPlayback).toHaveBeenCalledTimes(resets);
});
it("keeps the ready barrier through replacement endpointing and requires a fresh audio.start", async () => {
  await setup();
  await respond();
  chunks(2000, 2); // barge-in, still waiting for the server's ordered ready
  chunks(0, 7);
  const frames = mocks.audio.queuePlayback.mock.calls.length;
  responseAudio(); // old response before ready must not open the playback gate
  expect(mocks.audio.queuePlayback).toHaveBeenCalledTimes(frames);
  act(() => { mocks.control.onReady(); mocks.control.onAudioFrame(new ArrayBuffer(3200)); });
  expect(mocks.audio.queuePlayback).toHaveBeenCalledTimes(frames);
  responseAudio(); // fresh response after ready
  expect(mocks.audio.queuePlayback).toHaveBeenCalledTimes(frames + 1);
  act(() => mocks.control.onAudioFrame(new ArrayBuffer(3200)));
  expect(mocks.audio.queuePlayback).toHaveBeenCalledTimes(frames + 1);
});
it.each(["SPEECH_UNAVAILABLE", "PIPELINE_ERROR", "STT_ERROR", "TTS_ERROR", "NO_AGENT"])("%s stops capture and permits an explicit retry", async code => {
  await setup();
  await respond();
  act(() => mocks.control.onError(code, "Turn failed"));
  expect(screen.getByRole("alert")).toHaveTextContent("Turn failed");
  expect(screen.getByRole("button", { name: "Action: Wake device" })).toBeEnabled();
  expect(mocks.ws.sendJson).toHaveBeenLastCalledWith({ type: "abort" });
  expect(mocks.ws.setState).toHaveBeenLastCalledWith("connected");
  const frames = mocks.ws.sendAudioFrame.mock.calls.length;
  chunks(2000, 3);
  expect(mocks.ws.sendAudioFrame).toHaveBeenCalledTimes(frames);
  const played = mocks.audio.queuePlayback.mock.calls.length;
  responseAudio();
  expect(mocks.audio.queuePlayback).toHaveBeenCalledTimes(played);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Action: Wake device" })); });
  expect(screen.getByRole("button", { name: /Action: (Stop listening|Stop reply)/ })).toBeEnabled();
});
it("ignores unrelated device settings and preserves capture on unchanged effective mode", async () => {
  await setup();
  await respond();
  const calls = mocks.request.mock.calls.length;
  const stops = mocks.audio.stopCapture.mock.calls.length;
  const changed = (detail: object) => window.dispatchEvent(new CustomEvent("speech-settings-changed", { detail }));
  await act(async () => { changed({ scope: "device", deviceId: "other-device" }); });
  expect(mocks.request).toHaveBeenCalledTimes(calls);
  await act(async () => { changed({ scope: "global" }); });
  await act(async () => { changed({ scope: "device", deviceId: "opaque-id" }); });
  expect(mocks.audio.stopCapture).toHaveBeenCalledTimes(stops);
  expect(screen.getByRole("button", { name: /Action: (Stop listening|Stop reply)/ })).toBeEnabled();
  mocks.request.mockResolvedValueOnce({ ok: true, json: async () => ({ voice: { mode: "realtime" } }) });
  await act(async () => { changed({ scope: "global" }); });
  expect(mocks.audio.stopCapture).toHaveBeenCalledTimes(stops + 1);
  expect(screen.getByRole("radio", { name: "Live" })).toHaveAttribute("aria-checked", "true");
});

it("chat-only policy removes microphone and output controls without starting capture or choosing a fallback mode", async () => {
  await setup();
  const starts = mocks.audio.startCapture.mock.calls.length;
  const modeWrites = vi.mocked(localStorage.setItem).mock.calls.length;
  mocks.request.mockResolvedValueOnce({ ok: true, json: async () => ({
    voice: { mode: null }, policy: { chat_only: true, configured: true, available_modes: [], conflict: null },
  }) });
  await act(async () => { window.dispatchEvent(new CustomEvent("speech-settings-changed", { detail: { scope: "global" } })); });
  expect(screen.getByText("Chat-only · Voice unavailable. Use text below.")).toBeVisible();
  expect(screen.queryByRole("button", { name: /Hold to Talk|Action:/i })).not.toBeInTheDocument();
  expect(screen.queryByRole("radio", { name: "Live" })).not.toBeInTheDocument();
  expect(screen.queryByRole("slider", { name: "Output volume" })).not.toBeInTheDocument();
  fireEvent.keyDown(window, { key: " ", code: "Space" });
  fireEvent.keyUp(window, { key: " ", code: "Space" });
  expect(mocks.audio.startCapture).toHaveBeenCalledTimes(starts);
  expect(localStorage.setItem).toHaveBeenCalledTimes(modeWrites);
  expect(screen.getByLabelText("Message")).not.toBeVisible();
  fireEvent.click(screen.getByText("Chat", { exact: true }));
  expect(screen.getByLabelText("Message")).toBeEnabled();
});

it("plays idle announcements separately and applies remote volume and mute", async () => {
  await setup();
  const audio = new ArrayBuffer(3200);
  act(() => mocks.control.onAudioFrame(audio));
  expect(mocks.audio.queuePlayback).not.toHaveBeenCalled();
  act(() => mocks.control.onPushAudio(audio, 24000));
  expect(mocks.audio.setPlaybackRate).toHaveBeenLastCalledWith(24000);
  expect(mocks.audio.queuePlayback).toHaveBeenCalledWith(audio);
  act(() => mocks.control.onAudioEnd(false));
  expect(mocks.audio.resetPlayback).toHaveBeenCalledOnce();
  act(() => mocks.control.onControl({ type: "device.control", command: "set_volume", params: { volume: 35 } }));
  expect(mocks.audio.setOutputVolume).toHaveBeenLastCalledWith(0.35);
  act(() => mocks.control.onControl({ type: "device.control", command: "mute" }));
  expect(mocks.audio.setMuted).toHaveBeenLastCalledWith(true);
  act(() => mocks.control.onControl({ type: "device.control", command: "unmute" }));
  expect(mocks.audio.setMuted).toHaveBeenLastCalledWith(false);
});

it("keeps consecutive Pipeline voice and typed turns in one bounded chronological Chat", async () => {
  await setup();
  const typed = ["First typed", "Second typed"];
  const voiceTurn = (speech: string, reply: string) => act(() => {
    mocks.control.onTranscript(speech);
    mocks.control.onControl({ type: "transcript.reply", text: reply });
  });
  mocks.ws.sendText.mockImplementation(async (text: string) => ({
    requestId: "a".repeat(32),
    text: `Reply to ${text}`,
  }));
  const disclosure = screen.getByText("Chat", { exact: true });
  fireEvent.click(disclosure);
  const input = screen.getByLabelText("Message");
  for (const [i, message] of typed.entries()) {
    voiceTurn(`Speech ${i + 1}`, `Voice reply ${i + 1}`);
    fireEvent.change(input, { target: { value: message } });
    fireEvent.submit(input.closest("form")!);
    await screen.findByText(`Agent: Reply to ${message}`);
  }
  const rows = () => Array.from(screen.getByRole("list", { name: "Conversation transcript" }).children, row => row.textContent);
  expect(rows()).toEqual([
    "You: Speech 1", "Agent: Voice reply 1", "You: First typed", "Agent: Reply to First typed",
    "You: Speech 2", "Agent: Voice reply 2", "You: Second typed", "Agent: Reply to Second typed",
  ]);
  voiceTurn("More speech", "x".repeat(6000));
  expect(rows()).toEqual([`Agent: ${"x".repeat(5993)}`]);
});

it("coerces WebRTC and Live without changing the stored WebSocket interaction", async () => {
  await setup();
  const choice = (name: string) => screen.getByRole("radio", { name, exact: true });
  const handsFree = () => screen.getByRole("button", { name: "Hands-Free" });
  const expectSelected = (...names: string[]) => names.forEach(name =>
    expect(choice(name)).toHaveAttribute("aria-checked", "true"));
  expectSelected("WebSocket", "Pipeline");
  expect(handsFree()).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(handsFree());
  expectSelected("WebSocket", "Pipeline");
  expect(handsFree()).toHaveAttribute("aria-pressed", "false");

  fireEvent.click(choice("WebRTC"));
  expectSelected("WebRTC", "Pipeline");
  expect(handsFree()).toHaveAttribute("aria-pressed", "true");
  expect(handsFree()).toBeDisabled();
  fireEvent.click(choice("WebSocket"));
  expectSelected("WebSocket", "Pipeline");
  expect(handsFree()).toHaveAttribute("aria-pressed", "false");
  expect(handsFree()).toBeEnabled();

  fireEvent.click(choice("Live"));
  await waitFor(() => expectSelected("WebRTC", "Live"));
  expect(choice("WebSocket")).toBeDisabled();
  expect(handsFree()).toHaveAttribute("aria-pressed", "true");
  expect(handsFree()).toBeDisabled();
  fireEvent.click(choice("WebSocket"));
  expectSelected("WebRTC", "Live");
  expect(handsFree()).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(choice("Pipeline"));
  await waitFor(() => expectSelected("WebRTC", "Pipeline"));
  expect(handsFree()).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(choice("WebSocket"));
  expectSelected("WebSocket", "Pipeline");
  expect(handsFree()).toHaveAttribute("aria-pressed", "false");
  const patches = mocks.request.mock.calls.filter(([, init]) => init?.method === "PATCH");
  expect(patches.map(([, init]) => JSON.parse(init.body))).toEqual([{ mode: "realtime" }, { mode: "standard" }]);
});


it.each([
  { name: "custom same-origin path", advertised: "/custom/rtc/offer?route=browser",
    expected: () => `${location.origin}/custom/rtc/offer?route=browser` },
  { name: "absolute same-origin URL", advertised: `${location.origin}/custom/rtc/offer`,
    expected: () => `${location.origin}/custom/rtc/offer` },
  { name: "legacy hello", advertised: undefined, expected: () => undefined },
  { name: "external origin", advertised: "//elsewhere.example/offer" },
  { name: "different port", advertised: "http://localhost:12345/offer" },
  { name: "downgraded or upgraded scheme", advertised: location.origin.replace("http:", "https:") + "/offer" },
  { name: "same-origin blob URL", advertised: `blob:${location.origin}/id` },
  { name: "malformed URL", advertised: "https://[" },
  { name: "empty advertisement", advertised: "" },
  { name: "null advertisement", advertised: null },
])("handles WebRTC signaling for $name", async ({ advertised, expected }) => {
  await setup();
  fireEvent.click(screen.getByRole("radio", { name: "WebRTC" }));
  act(() => mocks.control.onControl({
    type: "hello", realtime: advertised === undefined ? {} : { offer_url: advertised },
  }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Action: Wake device" })); });
  if (expected) {
    expect(mocks.startRealtime).toHaveBeenCalledExactlyOnceWith("opaque-id", "credential", "pipeline", expected());
  } else {
    expect(mocks.startRealtime).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent("invalid or cross-origin WebRTC offer URL");
  }
});

it("recovers cleanly when pressing Action after a Live failure or stale history banner", async () => {
  await setup();
  fireEvent.click(screen.getByRole("radio", { name: "Live" }));
  await waitFor(() => expect(screen.getByRole("radio", { name: "Live" })).toHaveAttribute("aria-checked", "true"));

  // Simulate a prior Live auth/startup error surfaced via WS error control.
  act(() => {
    mocks.control.onError("REALTIME_PROVIDER_ERROR", "Realtime failed. Check the realtime provider credentials.");
  });
  expect(screen.getByRole("alert")).toHaveTextContent("Realtime failed.");
  expect(screen.getByRole("status")).toHaveTextContent("Voice needs attention");

  // Pressing Action immediately clears the stale error banner and starts a fresh Live session.
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Action: Wake device" }));
  });
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByRole("status")).not.toHaveTextContent("Voice needs attention");
  expect(mocks.startRealtime).toHaveBeenCalledTimes(1);

  // Simulate a stale history warning banner from an earlier session, then verify
  // saving global provider settings clears the banner without an off/on toggle.
  act(() => {
    mocks.control.onError("REALTIME_HISTORY_FAILED", "Some voice history could not be saved to the backend.");
  });
  expect(screen.getByRole("alert")).toHaveTextContent("Some voice history could not be saved");
  expect(screen.getByRole("status")).toHaveTextContent("Voice needs attention");

  await act(async () => {
    window.dispatchEvent(new CustomEvent("speech-settings-changed", { detail: { source: "settings", scope: "global" } }));
  });
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  expect(screen.getByRole("status")).not.toHaveTextContent("Voice needs attention");
});
