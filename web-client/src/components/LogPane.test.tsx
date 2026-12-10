import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { createMicHistory } from "../hooks/micHistory";
import LogPane from "./LogPane";

test("Monitor is a keyboard-accessible tab in the same resized pane, with scalar readouts", () => {
  const context = {
    setTransform: vi.fn(), clearRect: vi.fn(), beginPath: vi.fn(), setLineDash: vi.fn(),
    moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn(),
  };
  const getContext = vi.spyOn(HTMLCanvasElement.prototype, "getContext")
    .mockImplementation(() => context as unknown as CanvasRenderingContext2D);
  const rect = vi.spyOn(HTMLCanvasElement.prototype, "getBoundingClientRect").mockReturnValue(
    { width: 250, height: 80 } as DOMRect,
  );
  const dpr = vi.spyOn(window, "devicePixelRatio", "get").mockReturnValue(2);
  let time = 100;
  const history = createMicHistory(() => time);
  const sample = { micRms: 0.13, noiseFloorRms: 0.005, quietThreshold: 0.0125, prerollMs: 315 } as const;
  history.record({ ...sample, prerollState: "filling" });
  time += 60;
  history.record({ ...sample, prerollState: "holding" });
  try {
    render(<LogPane entries={[]} state="connected" transcript="" micHistory={history} onClear={vi.fn()} onClose={vi.fn()} />);
    const pane = screen.getByRole("region", { name: "Log" });
    const grip = screen.getByRole("separator", { name: "Resize Log" });
    fireEvent.keyDown(grip, { key: "ArrowUp" });
    expect(pane.style.blockSize).toBe("256px");
    expect(screen.getByRole("tabpanel", { name: "Log" })).toBeVisible();


    fireEvent.keyDown(screen.getByRole("tab", { name: "Log" }), { key: "ArrowRight" });
    expect(screen.getByRole("tab", { name: "Monitor" })).toHaveFocus();
    expect(screen.getByRole("tabpanel", { name: "Monitor" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Copy" })).not.toBeInTheDocument();
    const canvas = screen.getByRole("img") as HTMLCanvasElement;
    expect(screen.getByText("Holding")).toBeVisible();
    expect(screen.getByText("Noise Floor", { exact: true })).toBeVisible();
    expect(screen.getByText("Speaking Gate", { exact: true })).toBeVisible();
    expect(context.lineTo).toHaveBeenCalledTimes(3);
    const bar = pane.querySelector<HTMLElement>(".mic-monitor-lag-track > span")!;
    for (const [state, label] of [["filling", "Filling"], ["draining", "Draining"]] as const) {
      act(() => history.record({ ...sample, prerollState: state }));
      expect(screen.getByText(label)).toBeVisible();
      expect(bar.dataset.state).toBe(state);
    }
    expect(screen.getByText("-18 dBFS")).toBeVisible();
    expect(screen.getByText("-46 dBFS")).toBeVisible();
    expect(screen.getByText("-38 dBFS")).toBeVisible();
    expect(screen.getByText("315 ms")).toBeVisible();
    expect([canvas.width, canvas.height]).toEqual([500, 160]);
    expect(context.stroke).toHaveBeenCalled();
    expect(pane.style.blockSize).toBe("256px");
    fireEvent.click(screen.getByRole("tab", { name: "Log" }));
    history.record(undefined); // A disconnect while Log is selected.
    time += 60;
    fireEvent.click(screen.getByRole("tab", { name: "Monitor" }));
    expect(within(screen.getByRole("tabpanel", { name: "Monitor" })).getByText("Idle")).toBeVisible();
    expect(screen.getAllByText("—")).toHaveLength(4);
    const previousLines = context.lineTo.mock.calls.length;
    act(() => history.record({ ...sample, prerollMs: 0, prerollState: "idle" }));
    expect(screen.getByText("0 ms")).toBeVisible();
    expect(context.lineTo.mock.calls.length - previousLines).toBe(9); // Old segment only; no bridge.
    fireEvent.click(screen.getByRole("tab", { name: "Log" }));
    expect(screen.getByRole("tabpanel", { name: "Log" })).toBeVisible();
    expect(pane.style.blockSize).toBe("256px");
  } finally {
    getContext.mockRestore();
    rect.mockRestore();
    dpr.mockRestore();
  }
});

test("speaking requires a fresh active sample strictly above the gate", () => {
  vi.useFakeTimers();
  let time = 100;
  const history = createMicHistory(() => time);
  const ctx = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  const sample = { micRms: 0.0125, noiseFloorRms: 0.005, quietThreshold: 0.0125, prerollMs: 0, prerollState: "idle" } as const;
  try {
    render(<LogPane entries={[]} state="connected" transcript="" micHistory={history} onClear={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole("tab", { name: "Monitor" }));
    const pill = screen.getByText("SPEAKING");
    expect(pill.parentElement).toHaveClass("mic-monitor-lag");
    expect(pill.dataset.active).toBe("false");
    act(() => history.record(sample));
    expect(pill.dataset.active).toBe("false");
    act(() => history.record({ ...sample, micRms: 0.0124 }));
    expect(pill.dataset.active).toBe("false");
    act(() => history.record({ ...sample, micRms: 0.0126 }));
    expect(pill.dataset.active).toBe("true");
    act(() => history.record(undefined));
    expect(pill.dataset.active).toBe("false");
    act(() => history.record({ ...sample, micRms: 0.013 }));
    fireEvent.click(screen.getByRole("tab", { name: "Log" }));
    time += 300;
    fireEvent.click(screen.getByRole("tab", { name: "Monitor" }));
    const reopened = screen.getByText("SPEAKING");
    expect(reopened.dataset.active).toBe("false");
    act(() => history.record({ ...sample, micRms: 0.013 }));
    expect(reopened.dataset.active).toBe("true");
    time += 300;
    act(() => vi.advanceTimersByTime(300));
    expect(reopened.dataset.active).toBe("false");
  } finally {
    ctx.mockRestore();
    vi.useRealTimers();
  }
});
