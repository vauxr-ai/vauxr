import { act, fireEvent, render, screen } from "@testing-library/react";
import type { MicTelemetry } from "@vauxr/sdk";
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
  let report!: (sample: MicTelemetry | undefined) => void;
  const dispose = vi.fn();
  const watchMic = vi.fn((listener: typeof report) => { report = listener; return dispose; });
  try {
    render(<LogPane entries={[]} state="connected" transcript="" watchMic={watchMic} onClear={vi.fn()} onClose={vi.fn()} />);
    const pane = screen.getByRole("region", { name: "Log" });
    const grip = screen.getByRole("separator", { name: "Resize Log" });
    fireEvent.keyDown(grip, { key: "ArrowUp" });
    expect(pane.style.blockSize).toBe("256px");
    expect(screen.getByRole("tabpanel", { name: "Log" })).toBeVisible();
    expect(watchMic).not.toHaveBeenCalled();

    fireEvent.keyDown(screen.getByRole("tab", { name: "Log" }), { key: "ArrowRight" });
    expect(screen.getByRole("tab", { name: "Monitor" })).toHaveFocus();
    expect(screen.getByRole("tabpanel", { name: "Monitor" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Copy" })).not.toBeInTheDocument();
    const canvas = screen.getByRole("img") as HTMLCanvasElement;
    act(() => report({ micRms: 0.13, noiseFloorRms: 0.005, quietThreshold: 0.0125, prerollMs: 315 }));
    expect(screen.getByText("-18 dBFS")).toBeVisible();
    expect(screen.getByText("-46 dBFS")).toBeVisible();
    expect(screen.getByText("-38 dBFS")).toBeVisible();
    expect(screen.getByText("315 ms")).toBeVisible();
    expect([canvas.width, canvas.height]).toEqual([500, 160]);
    expect(context.stroke).toHaveBeenCalledTimes(3);
    expect(pane.style.blockSize).toBe("256px");
    fireEvent.click(screen.getByRole("tab", { name: "Log" }));
    expect(dispose).toHaveBeenCalledOnce();
    expect(screen.getByRole("tabpanel", { name: "Log" })).toBeVisible();
    expect(pane.style.blockSize).toBe("256px");
  } finally {
    getContext.mockRestore();
    rect.mockRestore();
    dpr.mockRestore();
  }
});
