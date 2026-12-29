import { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { VauxrClient } from "@vauxr/sdk";
import App from "./App";

const mocks = vi.hoisted(() => ({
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
  wsRef: {
    state: "connected" as string,
    setState: vi.fn(),
  },
  realtime: {
    state: "standby" as string,
    captureReady: false,
    receiveOnly: false,
    error: undefined as string | undefined,
    transcriptTurns: [] as Array<{ id: string; speaker: string; text: string }>,
    start: vi.fn(async () => {}),
    stop: vi.fn(),
    resume: vi.fn(),
    control: vi.fn(),
    followup: vi.fn(),
    watchMic: vi.fn(() => () => {}),
    monitorMic: vi.fn(() => () => {}),
  },
  request: vi.fn(),
}));

vi.mock("./auth/OwnerGate", () => ({ default: ({ children }: any) => children }));
vi.mock("./auth/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("./auth/api")>(),
  ownerFetch: (...args: any[]) => mocks.request(...args),
}));
vi.mock("./hooks/useAudio", () => ({
  browserAudio: () => mocks.audio,
  useAudio: () => mocks.audio,
}));
vi.mock("./hooks/useWebSocket", () => ({
  useWebSocket: (opts: any) => {
    mocks.control = opts;
    const [state, setState] = useState(mocks.wsRef.state);
    mocks.wsRef.state = state;
    return {
      state,
      connect: vi.fn(),
      disconnect: vi.fn(),
      sendVoiceStart: vi.fn(),
      sendAudioFrame: vi.fn(),
      sendJson: vi.fn(),
      setState: (next: string) => {
        mocks.wsRef.setState(next);
        mocks.wsRef.state = next;
        setState(next);
      },
      addLog: vi.fn(),
      log: [],
    };
  },
}));
vi.mock("./hooks/useRealtime", () => ({
  useRealtime: () => mocks.realtime,
}));
vi.mock("./components/Layout", () => ({ default: ({ main, talk }: any) => <>{main}{talk}</> }));
vi.mock("./components/ResizableSplit", () => ({ default: ({ top }: any) => top }));
vi.mock("./components/AccessPanel", () => ({ default: () => null }));
vi.mock("./components/ConfigPanel", () => ({
  default: ({ onConnect }: any) => (
    <button onClick={() => onConnect("ws://localhost/device", "opaque-id", "credential")}>
      Connect
    </button>
  ),
}));

beforeEach(() => {
  vi.clearAllMocks();
  mocks.wsRef.state = "connected";
  mocks.realtime.state = "standby";
  mocks.request.mockImplementation(async (path: string) => ({
    ok: true,
    json: async () => (path === "/api/agents" ? [] : { voice: { mode: "realtime" } }),
  }));
  vi.stubGlobal("WebSocket", class { close() {} });
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("localStorage", { getItem: () => null, setItem: vi.fn() });
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: { getUserMedia: vi.fn() },
  });
});

async function setupStandby() {
  const view = render(<App />);
  fireEvent.click(screen.getByText("Connect"));
  await waitFor(() =>
    expect(screen.getByRole("radio", { name: "Live" })).toHaveAttribute("aria-checked", "true"),
  );
  await waitFor(() =>
    expect(screen.getByText("Standby · voice input paused")).toBeInTheDocument(),
  );
  return view;
}

it("plays 0x03 push audio during WebRTC standby and transitions cleanly back without stopping realtime", async () => {
  const armSpy = vi.spyOn(VauxrClient.prototype, "armWake").mockResolvedValue(undefined);
  const disarmSpy = vi.spyOn(VauxrClient.prototype, "disarmWake").mockImplementation(() => {});

  await setupStandby();
  await waitFor(() => expect(armSpy).toHaveBeenCalledTimes(1));

  // Clear initial stop() calls from mode/setup, then track push audio lifecycle.
  mocks.realtime.stop.mockClear();
  disarmSpy.mockClear();
  armSpy.mockClear();

  const pcm = new ArrayBuffer(3200);
  act(() => {
    mocks.control.onAudioStart(24000);
    mocks.control.onAudioFrame(pcm); // Unsolicited 0x02 stays dropped without an active turn.
    mocks.control.onPushAudio(pcm, 24000);
  });

  expect(disarmSpy).toHaveBeenCalled();
  expect(mocks.audio.setPlaybackRate).toHaveBeenLastCalledWith(24000);
  expect(mocks.audio.queuePlayback).toHaveBeenCalledExactlyOnceWith(pcm);
  expect(mocks.wsRef.setState).toHaveBeenLastCalledWith("speaking");
  expect(screen.getByText("Playing announcement")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Action: Stop reply" })).toBeInTheDocument();
  expect(armSpy).not.toHaveBeenCalled();

  act(() => {
    mocks.control.onAudioEnd(false);
  });

  expect(mocks.audio.resetPlayback).toHaveBeenCalledOnce();
  expect(mocks.wsRef.setState).toHaveBeenLastCalledWith("connected");
  expect(mocks.realtime.stop).not.toHaveBeenCalled();
  expect(screen.queryByText("Playing announcement")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Action: Wake device" })).toBeInTheDocument();
  expect(screen.getByText("Standby · voice input paused")).toBeInTheDocument();
  await waitFor(() => expect(armSpy).toHaveBeenCalledTimes(1));

  armSpy.mockRestore();
  disarmSpy.mockRestore();
});

it.each(["listening", "speaking", "connecting"])(
  "blocks 0x03 push audio while realtime is %s",
  async (activeState) => {
    const view = await setupStandby();
    mocks.realtime.state = activeState;
    view.rerender(<App />);

    const pcm = new ArrayBuffer(3200);
    act(() => {
      mocks.control.onPushAudio(pcm, 24000);
    });

    expect(mocks.audio.queuePlayback).not.toHaveBeenCalled();
    expect(mocks.wsRef.setState).not.toHaveBeenCalledWith("speaking");
  },
);

it("plays 0x03 push audio after audio.start when idle/stopped and rearms wake cleanly on audio.end", async () => {
  const armSpy = vi.spyOn(VauxrClient.prototype, "armWake").mockResolvedValue(undefined);
  const disarmSpy = vi.spyOn(VauxrClient.prototype, "disarmWake").mockImplementation(() => {});
  mocks.realtime.state = "stopped";
  mocks.request.mockImplementation(async (path: string) => ({
    ok: true,
    json: async () => (path === "/api/agents" ? [] : { voice: { mode: "pipeline", interaction: "hands-free" } }),
  }));

  render(<App />);
  fireEvent.click(screen.getByText("Connect"));
  await waitFor(() => expect(armSpy).toHaveBeenCalledTimes(1));

  disarmSpy.mockClear();
  armSpy.mockClear();

  const pcm = new ArrayBuffer(3200);
  act(() => {
    mocks.control.onAudioStart(24000);
    mocks.control.onAudioFrame(pcm); // Turn TTS without an active turn is ignored.
    mocks.control.onPushAudio(pcm, 24000);
  });

  expect(disarmSpy).toHaveBeenCalled();
  expect(mocks.audio.setPlaybackRate).toHaveBeenLastCalledWith(24000);
  expect(mocks.audio.queuePlayback).toHaveBeenCalledExactlyOnceWith(pcm);
  expect(mocks.wsRef.setState).toHaveBeenLastCalledWith("speaking");
  expect(screen.getByText("Playing announcement")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Action: Stop reply" })).toBeInTheDocument();
  expect(armSpy).not.toHaveBeenCalled();

  act(() => {
    mocks.control.onAudioEnd(false);
  });

  expect(mocks.audio.resetPlayback).toHaveBeenCalledOnce();
  expect(mocks.wsRef.setState).toHaveBeenLastCalledWith("connected");
  expect(screen.queryByText("Playing announcement")).not.toBeInTheDocument();
  await waitFor(() => expect(armSpy).toHaveBeenCalledTimes(1));

  armSpy.mockRestore();
  disarmSpy.mockRestore();
});

it("plays 0x03 push audio during passive hands-free follow-up and stops passive capture first", async () => {
  const armSpy = vi.spyOn(VauxrClient.prototype, "armWake").mockResolvedValue(undefined);
  const disarmSpy = vi.spyOn(VauxrClient.prototype, "disarmWake").mockImplementation(() => {});
  mocks.realtime.state = "stopped";
  mocks.request.mockImplementation(async (path: string) => ({
    ok: true,
    json: async () => (path === "/api/agents" ? [] : { voice: { mode: "pipeline", interaction: "hands-free" } }),
  }));

  render(<App />);
  fireEvent.click(screen.getByText("Connect"));
  await waitFor(() => expect(armSpy).toHaveBeenCalledTimes(1));

  // Enter hands-free capture (passive listening, user has not spoken yet).
  fireEvent.click(screen.getByRole("button", { name: "Action: Wake device" }));
  await waitFor(() => expect(mocks.audio.startCapture).toHaveBeenCalledTimes(1));
  mocks.audio.stopCapture.mockClear();

  const pcm = new ArrayBuffer(3200);
  act(() => {
    mocks.control.onPushAudio(pcm, 24000);
  });

  expect(mocks.audio.stopCapture).toHaveBeenCalledOnce();
  expect(mocks.audio.setPlaybackRate).toHaveBeenLastCalledWith(24000);
  expect(mocks.audio.queuePlayback).toHaveBeenCalledExactlyOnceWith(pcm);
  expect(mocks.wsRef.setState).toHaveBeenLastCalledWith("speaking");
  expect(screen.getByText("Playing announcement")).toBeInTheDocument();

  armSpy.mockRestore();
  disarmSpy.mockRestore();
});
