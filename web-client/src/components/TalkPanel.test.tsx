import { VauxrState } from "@vauxr/sdk";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import TalkPanel from "./TalkPanel";

function renderPanel(
  overrides: Partial<React.ComponentProps<typeof TalkPanel>> = {},
) {
  const handlers = {
    onTalkStart: vi.fn(),
    onTalkEnd: vi.fn(),
    onSetVolume: vi.fn(),
    onToggleMute: vi.fn(),
    onVoiceChange: vi.fn(),
    onInterrupt: vi.fn(),
  };
  const props: React.ComponentProps<typeof TalkPanel> = {
    connectionState: "connected",
    isConnected: true,
    micUnavailable: false,
    talking: false,
    followUpListening: false,
    inputLevel: 0,
    outputVolume: 0.5,
    outputMuted: false,
    voice: { transport: "websocket", mode: "pipeline", interaction: "hold" },
    latencyMs: null,
    ...handlers,
    ...overrides,
  };
  render(<TalkPanel {...props} />);
  return handlers;
}

describe("TalkPanel", () => {
  it("renders helper text for the connected/idle state", () => {
    renderPanel({ connectionState: "connected" });
    expect(screen.getByTestId("talk-helper")).toHaveTextContent(
      /hold the button/i,
    );
  });

  it("renders helper text for the listening state", () => {
    renderPanel({ connectionState: "listening", talking: true });
    expect(screen.getByTestId("talk-helper")).toHaveTextContent(/listening/i);
  });

  it("shows the disconnected helper when not connected", () => {
    renderPanel({ connectionState: "disconnected", isConnected: false });
    expect(screen.getByTestId("talk-helper")).toHaveTextContent(/connect/i);
  });

  it("renders the Interrupt button only while speaking", () => {
    const handlers = renderPanel({ connectionState: "speaking" });
    const btn = screen.getByRole("button", { name: /interrupt/i });
    expect(btn).toBeInTheDocument();
    btn.click();
    expect(handlers.onInterrupt).toHaveBeenCalledTimes(1);
  });

  it("hides Interrupt when not speaking", () => {
    renderPanel({ connectionState: "connected" });
    expect(
      screen.queryByRole("button", { name: /interrupt/i }),
    ).not.toBeInTheDocument();
  });

  it("removes the segmented Interaction row", () => {
    renderPanel();
    expect(screen.queryByRole("radiogroup", { name: "Interaction" })).not.toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "Push-to-Talk" })).not.toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "Hands-Free" })).not.toBeInTheDocument();
  });

  it("renders Mic Mute, Sounds Mute, and Hands-Free toggle in the right-side rail", async () => {
    const user = userEvent.setup();
    const handlers = renderPanel({
      emulator: true,
      voice: { transport: "websocket", mode: "pipeline", interaction: "hold" },
    });

    const rail = screen.getByRole("group", { name: "Voice Assistant controls" });
    const buttons = rail.querySelectorAll("button");
    expect(buttons).toHaveLength(3);
    expect(screen.getByRole("button", { name: "Mute microphone" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Disable sound effects" })).toBeInTheDocument();

    const handsFree = screen.getByRole("button", { name: "Hands-Free" });
    expect(handsFree).toBeEnabled();
    expect(handsFree).toHaveAttribute("aria-pressed", "false");

    await user.click(handsFree);
    expect(handlers.onVoiceChange).toHaveBeenCalledWith({ interaction: "toggle" });
  });

  it("toggles Hands-Free to Push-to-Talk on WebSocket Pipeline and disables it on WebRTC", async () => {
    const user = userEvent.setup();
    const handlers = renderPanel({
      emulator: true,
      voice: { transport: "websocket", mode: "pipeline", interaction: "toggle" },
    });

    const handsFree = screen.getByRole("button", { name: "Hands-Free" });
    expect(handsFree).toBeEnabled();
    expect(handsFree).toHaveAttribute("aria-pressed", "true");
    await user.click(handsFree);
    expect(handlers.onVoiceChange).toHaveBeenCalledWith({ interaction: "hold" });

    renderPanel({
      emulator: true,
      voice: { transport: "webrtc", mode: "pipeline", interaction: "hold" },
    });
    const rtcButtons = screen.getAllByRole("button", { name: "Hands-Free" });
    const rtcHandsFree = rtcButtons[rtcButtons.length - 1];
    expect(rtcHandsFree).toBeDisabled();
    expect(rtcHandsFree).toHaveAttribute("aria-pressed", "true");
    expect(rtcHandsFree).toHaveAttribute("title", expect.stringMatching(/WebRTC uses Hands-Free/i));
  });

  it("renders the latency value when available", () => {
    renderPanel({ latencyMs: 412 });
    expect(screen.getByText("412 ms")).toBeInTheDocument();
  });

  it("renders an em-dash when latency is null", () => {
    renderPanel({ latencyMs: null });
    const latencyLabel = screen.getByText(/^latency$/i);
    const latencyValue =
      latencyLabel.parentElement!.querySelector("span:last-child");
    expect(latencyValue).toHaveTextContent("—");
  });

  it("propagates volume/mute callbacks to the slider", async () => {
    const user = userEvent.setup();
    const handlers = renderPanel({ outputMuted: false });
    await user.click(screen.getByRole("button", { name: /mute output/i }));
    expect(handlers.onToggleMute).toHaveBeenCalledTimes(1);
  });

  it("renders a single consolidated status message below the puck across states", () => {
    const cases: Array<[Partial<React.ComponentProps<typeof TalkPanel>>, string]> = [
      [{ deviceState: VauxrState.DISCONNECTED, isConnected: false }, "Powered off"],
      [{ deviceState: VauxrState.IDLE, outputMuted: true, micMuted: true }, "Ready"],
      [{ deviceState: VauxrState.PROCESSING, micMuted: true }, "Thinking"],
      [{ deviceState: VauxrState.SPEAKING, micMuted: true }, "Speaking"],
      [{ deviceState: VauxrState.LISTENING, outputMuted: true }, "Listening · Output muted"],
      [
        { deviceState: VauxrState.LISTENING, voice: { transport: "webrtc", mode: "live", interaction: "toggle" } },
        "Live listening",
      ],
      [
        { deviceState: VauxrState.LISTENING, rtcStarting: true, voice: { transport: "webrtc", mode: "live", interaction: "toggle" } },
        "You can start speaking",
      ],
      [{ deviceState: VauxrState.SPEAKING, playbackOnly: true }, "Live reply · Mic off"],
      [{ deviceState: VauxrState.IDLE, rtcStarting: true, receiveOnly: true }, "Preparing reply · Mic off"],
      [{ deviceState: VauxrState.STANDBY }, "Standby · voice input paused"],
      [{ deviceState: VauxrState.ERROR }, "Voice needs attention"],
    ];

    for (const [overrides, expected] of cases) {
      const { unmount } = render(
        <TalkPanel
          emulator
          connectionState="connected"
          isConnected
          micUnavailable={false}
          talking={false}
          followUpListening={false}
          inputLevel={0}
          outputVolume={0.5}
          outputMuted={false}
          voice={{ transport: "websocket", mode: "pipeline", interaction: "hold" }}
          latencyMs={null}
          onTalkStart={vi.fn()}
          onTalkEnd={vi.fn()}
          onSetVolume={vi.fn()}
          onToggleMute={vi.fn()}
          onVoiceChange={vi.fn()}
          onInterrupt={vi.fn()}
          {...overrides}
        />,
      );
      const statuses = screen.getAllByRole("status");
      expect(statuses).toHaveLength(1);
      expect(statuses[0]).toHaveClass("emulator-state", "voice-status-line");
      expect(statuses[0]).toHaveTextContent(expected);
      unmount();
    }
  });
});

it.each(["toggle", "live"] as const)(
  "%s starts once on click and supports a focused Space press",
  async (mode) => {
    const handlers = renderPanel({ voice: mode === "live"
      ? { transport: "webrtc", mode: "live", interaction: "toggle" }
      : { transport: "websocket", mode: "pipeline", interaction: "toggle" } });
    const button = screen.getByRole("button", { name: "Start listening" });
    await userEvent.click(button);
    expect(handlers.onTalkStart).toHaveBeenCalledTimes(1);
    await userEvent.keyboard(" ");
    expect(handlers.onTalkStart).toHaveBeenCalledTimes(2);
  },
);

it("push-to-talk releases on blur and can interrupt processing", () => {
  const handlers = renderPanel({ connectionState: "processing" });
  const button = screen.getByRole("button", { name: "Thinking..." });
  expect(button).toBeEnabled();
  fireEvent.mouseDown(button);
  expect(handlers.onTalkStart).toHaveBeenCalledTimes(1);
  fireEvent.blur(button);
  expect(handlers.onTalkEnd).toHaveBeenCalledTimes(1);
});

it.each([
  ["processing", "Thinking…"],
  ["speaking", "Vauxr is responding."],
] as const)(
  "shows %s during hands-free capture and keeps explicit stop available",
  async (state, helper) => {
    const handlers = renderPanel({
      voice: { transport: "websocket", mode: "pipeline", interaction: "toggle" },
      talking: true,
      connectionState: state,
    });
    expect(screen.getByTestId("talk-helper")).toHaveTextContent(helper);
    await userEvent.click(
      screen.getByRole("button", { name: "Stop listening" }),
    );
    expect(handlers.onTalkStart).toHaveBeenCalledTimes(1);
  },
);

it.each([
  [true, "Stop reply"],
  [false, "Stop listening"],
] as const)("labels the active Realtime control for playbackOnly=%s", async (playbackOnly, label) => {
  const handlers = renderPanel({
    voice: { transport: "webrtc", mode: "live", interaction: "toggle" },
    talking: true,
    playbackOnly,
    connectionState: "speaking",
  });

  await userEvent.click(screen.getByRole("button", { name: label }));
  expect(handlers.onTalkStart).toHaveBeenCalledTimes(1);
});

it("offers cancellation while a Realtime microphone request is pending", async () => {
  const handlers = renderPanel({
    voice: { transport: "webrtc", mode: "live", interaction: "toggle" },
    talking: true,
    microphonePending: true,
  });
  await userEvent.click(screen.getByRole("button", { name: "Cancel microphone request" }));
  expect(handlers.onTalkStart).toHaveBeenCalledOnce();
});

it("renders Waking voice engine... with operable cancellation and clears when ready", async () => {
  const onAction = vi.fn();
  const baseProps: React.ComponentProps<typeof TalkPanel> = {
    emulator: true,
    deviceState: VauxrState.IDLE,
    rtcStarting: true,
    waking: true,
    connectionState: "connected",
    isConnected: true,
    micUnavailable: false,
    talking: true,
    followUpListening: false,
    inputLevel: 0,
    outputVolume: 0.5,
    outputMuted: false,
    voice: { transport: "webrtc", mode: "live", interaction: "toggle" },
    latencyMs: null,
    onAction,
    onTalkStart: vi.fn(),
    onTalkEnd: vi.fn(),
    onSetVolume: vi.fn(),
    onToggleMute: vi.fn(),
    onVoiceChange: vi.fn(),
    onInterrupt: vi.fn(),
  };
  const { rerender } = render(<TalkPanel {...baseProps} />);
  expect(screen.getByRole("status")).toHaveTextContent("Waking voice engine...");
  const cancelBtn = screen.getByRole("button", { name: "Action: Cancel startup" });
  expect(cancelBtn).toBeEnabled();
  await userEvent.click(cancelBtn);
  expect(onAction).toHaveBeenCalledOnce();

  rerender(
    <TalkPanel
      {...baseProps}
      waking={false}
      rtcStarting={false}
      deviceState={VauxrState.LISTENING}
    />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("Live listening");
});

it("shows Waking voice engine... in non-emulator TalkPanel helper", () => {
  renderPanel({ waking: true, connectionState: "processing" });
  expect(screen.getByTestId("talk-helper")).toHaveTextContent("Waking voice engine...");
});
