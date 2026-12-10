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
    voice: { transport: "websocket", mode: "standard", interaction: "hold" },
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

  it("highlights the active talk mode and switches when clicked", async () => {
    const user = userEvent.setup();
    const handlers = renderPanel();

    const radios = screen.getByRole("radiogroup", { name: "Interaction" }).querySelectorAll("button");
    expect(radios[0]).toHaveAttribute("aria-checked", "true");
    expect(radios[1]).toHaveAttribute("aria-checked", "false");

    await user.click(radios[1]);
    expect(handlers.onVoiceChange).toHaveBeenCalledWith({ interaction: "toggle" });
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
});

it.each(["toggle", "realtime"] as const)(
  "%s starts once on click and supports a focused Space press",
  async (mode) => {
    const handlers = renderPanel({ voice: mode === "realtime"
      ? { transport: "webrtc", mode: "realtime", interaction: "toggle" }
      : { transport: "websocket", mode: "standard", interaction: "toggle" } });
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
      voice: { transport: "websocket", mode: "standard", interaction: "toggle" },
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
    voice: { transport: "webrtc", mode: "realtime", interaction: "toggle" },
    talking: true,
    playbackOnly,
    connectionState: "speaking",
  });

  await userEvent.click(screen.getByRole("button", { name: label }));
  expect(handlers.onTalkStart).toHaveBeenCalledTimes(1);
});

it("offers cancellation while a Realtime microphone request is pending", async () => {
  const handlers = renderPanel({
    voice: { transport: "webrtc", mode: "realtime", interaction: "toggle" },
    talking: true,
    microphonePending: true,
  });
  await userEvent.click(screen.getByRole("button", { name: "Cancel microphone request" }));
  expect(handlers.onTalkStart).toHaveBeenCalledOnce();
});
