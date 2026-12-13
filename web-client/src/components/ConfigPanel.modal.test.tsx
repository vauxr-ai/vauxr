import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ConfigPanel from "./ConfigPanel";

const browserIdentityMock = vi.fn();
const maintainIdentityMock = vi.fn();

vi.mock("../auth/browser", () => ({
  browserIdentity: (...args: unknown[]) => browserIdentityMock(...args),
  maintainIdentity: (...args: unknown[]) => maintainIdentityMock(...args),
}));

function Harness() {
  const [slot, setSlot] = useState<HTMLDivElement | null>(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [error, setError] = useState("");
  const [connected, setConnected] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);

  return (
    <div>
      <div ref={setSlot} data-testid="power-slot" />
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setModalOpen(true)}
      >
        {connected ? "Connected" : "Disconnected"}
      </button>
      {error && !modalOpen && <p role="alert">{error}</p>}
      <ConfigPanel
        powerSlot={slot}
        modalOpen={modalOpen}
        onCloseModal={() => setModalOpen(false)}
        returnFocus={triggerRef}
        connected={connected}
        onErrorChange={setError}
        onConnect={() => setConnected(true)}
        onDisconnect={() => setConnected(false)}
      />
    </div>
  );
}

describe("ConfigPanel modal & manual re-enrollment fallback", () => {
  beforeEach(() => {
    browserIdentityMock.mockReset();
    maintainIdentityMock.mockReset();
    vi.stubGlobal("isSecureContext", true);
    vi.stubGlobal("crypto", { subtle: {} });
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: {
        request: async (_name: string, _opts: unknown, cb: (lock: object) => Promise<void>) =>
          cb({}),
      },
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("keeps Voice Assistant clean when modal is closed, surfaces auto-recovery failure, and allows manual Re-enroll this browser fallback", async () => {
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(window, "confirm").mockReturnValue(true);
    browserIdentityMock
      .mockRejectedValueOnce(new Error("Request failed (503). Refresh status before retrying."))
      .mockResolvedValueOnce({ deviceId: "dev_manual", token: "vx_dev_manual" });

    const user = userEvent.setup();
    render(<Harness />);

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByText("Browser voice connection")).not.toBeInTheDocument();

    // Auto re-enrollment fails on power-on -> surfaced via alert & console.error
    await user.click(screen.getByRole("switch", { name: "Power" }));
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("Request failed (503)"),
    );
    expect(errSpy).toHaveBeenCalledWith(
      expect.stringContaining("[vauxr] Browser voice connection/enrollment failed (recover=false)"),
    );

    // Open modal from sidebar pill -> shows alert + manual fallback button
    await user.click(screen.getByRole("button", { name: "Disconnected" }));
    expect(screen.getByRole("dialog", { name: "Browser voice connection" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Re-enroll this browser" }));
    await waitFor(() =>
      expect(browserIdentityMock).toHaveBeenLastCalledWith(true),
    );
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Connected" })).toBeInTheDocument(),
    );

    // Closing modal keeps connection active (does not disconnect)
    await user.click(screen.getByRole("button", { name: "Close dialog" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Power" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("button", { name: "Connected" })).toBeInTheDocument();
  });
});
