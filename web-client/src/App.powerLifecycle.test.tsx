import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import App from "./App";

const mocks = vi.hoisted(() => ({
  savedIdentity: { deviceId: "browser-dev-1" } as { deviceId: string } | undefined,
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
  wsState: "disconnected" as string,
  wsLog: [] as Array<{ ts: number; dir: "tx" | "rx" | "sys"; text: string }>,
  wsConnect: vi.fn(),
  wsDisconnect: vi.fn(),
  rtState: "stopped" as string,
  rtError: "" as string,
  rtTranscript: "" as string,
  rtStop: vi.fn(),
  rtClearError: vi.fn(),
  rtClearTranscript: vi.fn(),
  rtControl: vi.fn(),
  control: {} as any,
  request: vi.fn(),
}));

vi.mock("./auth/OwnerGate", () => ({ default: ({ children }: any) => children }));
vi.mock("./auth/browser", () => ({
  readIdentity: vi.fn(async () => mocks.savedIdentity),
}));
vi.mock("./auth/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./auth/api")>()),
  ownerFetch: (...args: any[]) => mocks.request(...args),
}));
vi.mock("./hooks/useAudio", () => ({
  browserAudio: () => mocks.audio,
  useAudio: () => mocks.audio,
}));
vi.mock("./hooks/useWebSocket", () => ({
  useWebSocket: (opts: any) => {
    mocks.control = opts;
    return {
      get state() { return mocks.wsState; },
      connectionError: "",
      log: mocks.wsLog,
      connect: mocks.wsConnect,
      disconnect: mocks.wsDisconnect,
      sendVoiceStart: vi.fn(),
      sendAudioFrame: vi.fn(),
      sendJson: vi.fn(),
      sendText: vi.fn(),
      setState: vi.fn((next: string) => { mocks.wsState = next; }),
      addLog: vi.fn((dir: "tx" | "rx" | "sys", text: string) => {
        mocks.wsLog.push({ ts: Date.now(), dir, text });
      }),
      clearLog: vi.fn(),
    };
  },
}));
vi.mock("./hooks/useRealtime", async (importOriginal) => {
  const { useRealtime } = await importOriginal<typeof import("./hooks/useRealtime")>();
  return {
    useRealtime: (...args: Parameters<typeof useRealtime>) => {
      const base = useRealtime(...args);
      return {
        ...base,
        get state() { return mocks.rtState as any; },
        get error() { return mocks.rtError; },
        get transcript() { return mocks.rtTranscript; },
        stop: () => {
          mocks.rtStop();
          mocks.rtState = "stopped";
          mocks.rtError = "";
        },
        clearError: () => {
          mocks.rtClearError();
          mocks.rtError = "";
        },
        clearTranscript: () => {
          mocks.rtClearTranscript();
          mocks.rtTranscript = "";
        },
        control: (msg: any) => {
          mocks.rtControl(msg);
          if (msg.type === "audio.start") mocks.rtState = "speaking";
          return base.control(msg);
        },
      };
    },
  };
});
vi.mock("./components/Layout", () => ({
  default: ({ main, talk, log }: any) => <>{main}{talk}{log}</>,
}));
vi.mock("./components/ResizableSplit", () => ({ default: ({ top }: any) => top }));
vi.mock("./components/ConfigPanel", () => ({
  default: ({ onConnect, onDisconnect, onPowerOn, onPowerChange }: any) => (
    <div>
      <button
        onClick={() => {
          onPowerOn?.();
          onPowerChange?.(true);
          onConnect("wss://localhost/device", "browser-dev-1", "vx_dev_token");
        }}
      >
        Power On
      </button>
      <button
        onClick={() => {
          onPowerChange?.(false);
          onDisconnect();
        }}
      >
        Power Off
      </button>
    </div>
  ),
}));

beforeEach(() => {
  vi.clearAllMocks();
  mocks.savedIdentity = { deviceId: "browser-dev-1" };
  mocks.wsState = "disconnected";
  mocks.wsLog = [{ ts: 1, dir: "sys", text: "Prior session log entry" }];
  mocks.rtState = "stopped";
  mocks.rtError = "";
  mocks.rtTranscript = "";
  mocks.request.mockImplementation(async (path: string) => {
    if (path === "/api/agents") {
      return {
        ok: true,
        json: async () => [
          { id: "support", name: "Vauxr Support", active: true },
          { id: "nova", name: "Nova", active: false },
        ],
      };
    }
    if (path === "/api/devices/browser-dev-1/speech") {
      return {
        ok: true,
        json: async () => ({
          voice: { mode: "standard" },
          policy: {
            assigned: true,
            agent_id: "nova",
            available_modes: ["standard", "live"],
            agents: [
              { id: "support", name: "Vauxr Support" },
              { id: "nova", name: "Nova" },
            ],
          },
        }),
      };
    }
    return { ok: true, json: async () => ({}) };
  });
  vi.stubGlobal("WebSocket", class { close() {} });
  vi.stubGlobal("indexedDB", {});
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("localStorage", { getItem: () => null, setItem: vi.fn() });
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: { getUserMedia: vi.fn() },
  });
});

describe("Power Off / Power On lifecycle and waking error cleanup", () => {
  it("loads assigned agent while Powered Off and keeps it across reconnect without flashing Vauxr Support", async () => {
    render(<App />);
    const expand = screen.queryByRole("button", { name: "Expand Voice Assistant" });
    if (expand) fireEvent.click(expand);
    await waitFor(() => {
      expect(document.querySelector(".assistant-route h2")).toHaveTextContent("Nova");
    });

    fireEvent.click(screen.getByText("Power On"));
    expect(document.querySelector(".assistant-route h2")).toHaveTextContent("Nova");
  });

  it("clears stale waking error and transcript on Power Off and Power On while keeping log entries", async () => {
    mocks.wsState = "connected";
    mocks.rtError = "Voice engine did not finish waking in time. Please try again.";
    const { rerender } = render(<App />);

    fireEvent.click(screen.getByText("Power On"));
    expect(mocks.rtClearError).toHaveBeenCalled();

    act(() => {
      mocks.control.onTranscript("Hello, Nova. Can you hear me?");
    });
    mocks.rtError = "Voice engine did not finish waking in time. Please try again.";
    rerender(<App />);

    fireEvent.click(screen.getByText("Power Off"));
    mocks.wsState = "disconnected";
    rerender(<App />);

    expect(mocks.rtClearError.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(mocks.rtClearTranscript).toHaveBeenCalled();
    expect(screen.queryByText("Voice engine did not finish waking in time. Please try again.")).not.toBeInTheDocument();
    expect(screen.queryByText("Voice needs attention")).not.toBeInTheDocument();
    expect(screen.queryByText(/Hello, Nova\. Can you hear me\?/)).not.toBeInTheDocument();

    expect(mocks.wsLog.some((e) => e.text === "Prior session log entry")).toBe(true);
  });

  it("never puts the LED ring into ERROR state while Powered Off", async () => {
    mocks.wsState = "disconnected";
    mocks.rtError = "Voice engine did not finish waking in time. Please try again.";
    render(<App />);

    const stage = document.querySelector(".emulator-stage");
    expect(stage?.getAttribute("data-state")).toBe("disconnected");
    expect(screen.queryByText("Voice needs attention")).not.toBeInTheDocument();
  });

  it("surfaces transient speech errors without disconnecting and auto-clears on next transcript", async () => {
    mocks.wsState = "connected";
    render(<App />);
    fireEvent.click(screen.getByText("Power On"));

    act(() => {
      mocks.control.onError("SPEECH_STT_UNAVAILABLE", "Speech STT provider temporarily unavailable (HTTP 502). Try speaking again.");
    });
    expect(screen.getByText(/HTTP 502/)).toBeInTheDocument();
    expect(mocks.wsDisconnect).not.toHaveBeenCalled();

    act(() => {
      mocks.control.onTranscript("Testing recovery");
    });
    expect(screen.queryByText(/HTTP 502/)).not.toBeInTheDocument();
  });

  it("forwards audio.start and voice.status to realtime.control while clearing transient errors", async () => {
    mocks.wsState = "connected";
    mocks.rtState = "processing";
    const { rerender } = render(<App />);
    fireEvent.click(screen.getByText("Power On"));

    act(() => {
      mocks.control.onError("SPEECH_TTS_UNAVAILABLE", "Speech TTS provider temporarily unavailable (HTTP 502).");
    });
    expect(screen.getByText(/HTTP 502/)).toBeInTheDocument();

    act(() => {
      mocks.control.onControl({ type: "audio.start", sample_rate: 24000 });
    });
    rerender(<App />);
    expect(mocks.rtControl).toHaveBeenCalledWith({ type: "audio.start", sample_rate: 24000 });
    expect(screen.queryByText(/HTTP 502/)).not.toBeInTheDocument();
    expect(mocks.rtState).toBe("speaking");

    act(() => {
      mocks.control.onControl({ type: "voice.status", status: "waking", reason: "voice_engine_waking" });
    });
    expect(mocks.rtControl).toHaveBeenCalledWith({ type: "voice.status", status: "waking", reason: "voice_engine_waking" });
  });

  it("stops WebRTC and surfaces Voice needs attention on fatal SPEECH_STT_NOT_FOUND errors", async () => {
    mocks.wsState = "connected";
    mocks.rtState = "listening";
    render(<App />);
    fireEvent.click(screen.getByText("Power On"));

    act(() => {
      mocks.control.onControl({
        type: "error",
        code: "SPEECH_STT_NOT_FOUND",
        message: "Speech STT model not found (HTTP 404). Check the configured STT model.",
        fatal: true,
      });
    });

    expect(mocks.rtStop).toHaveBeenCalled();
    expect(screen.getByText("Voice needs attention")).toBeInTheDocument();
    expect(
      screen.getByText("Speech STT model not found (HTTP 404). Check the configured STT model."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Ready")).not.toBeInTheDocument();
  });
});
