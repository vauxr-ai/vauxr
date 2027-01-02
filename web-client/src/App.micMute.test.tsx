import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import App from "./App";

const mocks = vi.hoisted(() => ({
  pcm: undefined as undefined | ((pcm: Int16Array) => void),
  control: {} as any,
  audio: {
    startCapture: vi.fn(),
    stopCapture: vi.fn(),
    stopPlayback: vi.fn(),
    setOutputVolume: vi.fn(),
    setMuted: vi.fn(),
    queuePlayback: vi.fn(),
    setPlaybackRate: vi.fn(),
    resetPlayback: vi.fn(),
  },
  ws: {
    state: "connected",
    connect: vi.fn(),
    disconnect: vi.fn(),
    sendVoiceStart: vi.fn(),
    sendAudioFrame: vi.fn(),
    sendJson: vi.fn(),
    sendText: vi.fn(),
    setState: vi.fn(),
    addLog: vi.fn(),
    log: [],
  },
  request: vi.fn(),
  rtState: "stopped" as string,
  rtStart: vi.fn(async () => {}),
  rtStop: vi.fn(),
  rtSetMicMuted: vi.fn(),
}));

vi.mock("./auth/OwnerGate", () => ({ default: ({ children }: any) => children }));
vi.mock("./auth/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./auth/api")>()),
  ownerFetch: (...args: any[]) => mocks.request(...args),
}));
vi.mock("./hooks/useAudio", () => ({
  browserAudio: () => mocks.audio,
  useAudio: (opts: any) => {
    mocks.pcm = opts.onPcmChunk;
    return mocks.audio;
  },
}));
vi.mock("./hooks/useWebSocket", () => ({
  useWebSocket: (opts: any) => {
    mocks.control = opts;
    return mocks.ws;
  },
}));
vi.mock("./hooks/useRealtime", async (importOriginal) => {
  const { useRealtime } = await importOriginal<typeof import("./hooks/useRealtime")>();
  return {
    useRealtime: (...args: Parameters<typeof useRealtime>) => {
      const base = useRealtime(...args);
      return {
        ...base,
        get state() {
          return mocks.rtState as any;
        },
        start: mocks.rtStart,
        stop: mocks.rtStop,
        setMicMuted: mocks.rtSetMicMuted,
      };
    },
  };
});
vi.mock("./components/Layout", () => ({ default: ({ main, talk }: any) => <>{main}{talk}</> }));
vi.mock("./components/ResizableSplit", () => ({ default: ({ top }: any) => top }));
vi.mock("./components/ConfigPanel", () => ({
  default: ({ onConnect }: any) => (
    <button onClick={() => onConnect("ws://localhost/device", "opaque-id", "credential")}>Connect</button>
  ),
}));

beforeEach(() => {
  vi.clearAllMocks();
  mocks.ws.state = "connected";
  mocks.rtState = "stopped";
  mocks.audio.startCapture.mockResolvedValue(undefined);
  mocks.request.mockImplementation(async (path: string) => ({
    ok: true,
    json: async () => (path === "/api/agents" ? [] : { voice: { mode: "standard" } }),
  }));
  vi.stubGlobal("WebSocket", class { close() {} });
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("localStorage", { getItem: () => null, setItem: vi.fn() });
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: { getUserMedia: vi.fn() },
  });
});

async function connectApp() {
  render(<App />);
  fireEvent.click(screen.getByText("Connect"));
  const muteBtn = await screen.findByRole("button", { name: "Mute microphone" });
  await waitFor(() => expect(muteBtn).toBeEnabled());
  return muteBtn;
}

describe("non-destructive microphone mute", () => {
  it("mutes outbound mic during thinking without aborting, disconnecting, or changing status/LED pattern", async () => {
    mocks.rtState = "processing";
    const muteBtn = await connectApp();
    const statusEl = screen.getByRole("status");
    const statusBefore = statusEl.textContent;
    const ringBefore = document.querySelector(".emulator-ring")?.innerHTML;

    fireEvent.click(muteBtn);

    expect(mocks.rtSetMicMuted).toHaveBeenLastCalledWith(true);
    expect(mocks.rtStop).not.toHaveBeenCalled();
    expect(mocks.audio.stopPlayback).not.toHaveBeenCalled();
    expect(mocks.ws.disconnect).not.toHaveBeenCalled();
    expect(mocks.ws.sendJson).not.toHaveBeenCalledWith({ type: "abort" });
    expect(statusEl.textContent).toBe(statusBefore);
    expect(statusEl.textContent).not.toContain("Mic muted");
    expect(document.querySelector(".emulator-ring")?.innerHTML).toBe(ringBefore);

    // Unmuting re-enables the mic without reconnecting.
    const unmuteBtn = screen.getByRole("button", { name: "Unmute microphone" });
    fireEvent.click(unmuteBtn);
    expect(mocks.rtSetMicMuted).toHaveBeenLastCalledWith(false);
    expect(mocks.rtStart).not.toHaveBeenCalled();
  });

  it("mutes outbound mic during speaking without stopping assistant playback", async () => {
    mocks.rtState = "speaking";
    const muteBtn = await connectApp();

    fireEvent.click(muteBtn);

    expect(mocks.rtSetMicMuted).toHaveBeenLastCalledWith(true);
    expect(mocks.rtStop).not.toHaveBeenCalled();
    expect(mocks.audio.stopPlayback).not.toHaveBeenCalled();
    expect(mocks.ws.disconnect).not.toHaveBeenCalled();
    expect(mocks.ws.sendJson).not.toHaveBeenCalledWith({ type: "abort" });
  });

  it("mutes outbound mic during waking/connecting without cancelling connection startup", async () => {
    mocks.rtState = "connecting";
    const muteBtn = await connectApp();

    fireEvent.click(muteBtn);

    expect(mocks.rtSetMicMuted).toHaveBeenLastCalledWith(true);
    expect(mocks.rtStop).not.toHaveBeenCalled();
    expect(mocks.ws.disconnect).not.toHaveBeenCalled();
    expect(mocks.ws.sendJson).not.toHaveBeenCalledWith({ type: "abort" });
  });
});
