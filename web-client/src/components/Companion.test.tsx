import { act, render, screen } from "@testing-library/react";
import Assistant from "./Assistant";

it("restores prior inert states only on owned management and navigation elements", () => {
  let matches = true;
  let resize = () => {};
  vi.stubGlobal("matchMedia", () => ({
    get matches() {
      return matches;
    },
    addEventListener: (_: string, callback: () => void) => {
      resize = callback;
    },
    removeEventListener: vi.fn(),
  }));
  const management = document.createElement("main");
  management.className = "management";
  management.inert = true;
  const sidebar = document.createElement("aside");
  sidebar.className = "app-sidebar";
  sidebar.inert = false;
  const unrelated = document.createElement("div");
  unrelated.inert = true;
  const shell = document.createElement("div");
  shell.className = "app-shell";
  const host = document.createElement("div");
  shell.append(management, sidebar, host);
  document.body.append(shell, unrelated);
  const props = {
    onOpen: vi.fn(),
    route: "Helper",
    state: "Ready",
    connection: <button>Connect</button>,
    children: <button>Talk</button>,
  };
  const view = render(<Assistant {...props} open />, { container: host });
  expect(management.inert).toBe(true);
  expect(sidebar.inert).toBe(true);
  expect(unrelated.inert).toBe(true);
  expect(screen.queryByText(/^Viewing /)).not.toBeInTheDocument();
  expect(screen.queryByText(/Browser conversation route/)).not.toBeInTheDocument();
  act(() => {
    matches = false;
    resize();
  });
  expect(management.inert).toBe(true);
  expect(sidebar.inert).toBe(false);
  act(() => {
    matches = true;
    resize();
  });
  view.rerender(<Assistant {...props} open={false} />);
  expect(management.inert).toBe(true);
  expect(sidebar.inert).toBe(false);
  expect(unrelated.inert).toBe(true);
  view.unmount();
  expect(management.inert).toBe(true);
  shell.remove();
  unrelated.remove();
  vi.unstubAllGlobals();
});

it("does not trap focus on controls inside collapsed advanced details", async () => {
  vi.stubGlobal("matchMedia", () => ({
    matches: true,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const rectangles = vi
    .spyOn(HTMLElement.prototype, "getClientRects")
    .mockReturnValue([{}] as unknown as DOMRectList);
  const view = render(
    <Assistant
      open
      onOpen={vi.fn()}
      route="Shared helper"
      state="Ready"
      connection={
        <details>
          <summary>Advanced connection</summary>
          <button>Hidden re-enrollment</button>
        </details>
      }
    >
      <button>Start voice</button>
    </Assistant>,
  );
  const close = screen.getByRole("button", {
    name: "Collapse Voice Assistant",
  });
  close.focus();
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.keyDown(close, { key: "Tab", shiftKey: true });
  expect(screen.getByText("Advanced connection")).toHaveFocus();
  view.unmount();
  rectangles.mockRestore();
  vi.unstubAllGlobals();
});

it("reserves the measured dock height as it grows and restores its owned style on cleanup", () => {
  vi.stubGlobal("innerHeight", 844);
  let top = 700;
  const rectangle = vi
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockImplementation(() => ({ top }) as DOMRect);
  const resizeCallbacks: ResizeObserverCallback[] = [];
  const disconnect = vi.fn();
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: ResizeObserverCallback) {
        resizeCallbacks.push(callback);
      }
      observe() {}
      disconnect = disconnect;
    },
  );
  const shell = document.createElement("div");
  shell.className = "app-shell";
  shell.style.setProperty("--voice-dock-reserve", "72px");
  const host = document.createElement("div");
  shell.append(host);
  document.body.append(shell);
  const props = {
    onOpen: vi.fn(),
    context: "Devices",
    route: "Agent",
    state: "Ready",
    connection: <button>Disconnect</button>,
    children: <button>Talk</button>,
  };
  const view = render(<Assistant {...props} open={false} />, {
    container: host,
  });
  expect(shell.style.getPropertyValue("--voice-dock-reserve")).toBe("144px");
  act(() => {
    top = 620;
    resizeCallbacks[0]([], {} as ResizeObserver);
  });
  expect(shell.style.getPropertyValue("--voice-dock-reserve")).toBe("224px");
  view.rerender(<Assistant {...props} open />);
  expect(shell.style.getPropertyValue("--voice-dock-reserve")).toBe("0px");
  view.unmount();
  expect(shell.style.getPropertyValue("--voice-dock-reserve")).toBe("72px");
  expect(disconnect).toHaveBeenCalled();
  rectangle.mockRestore();
  shell.remove();
  vi.unstubAllGlobals();
});

it("removes the heading and status from the minimized dock and labels the icon-only expander", () => {
  const props = { onOpen: vi.fn(), route: "Agent", state: "Ready", connection: null, children: null };
  const view = render(<Assistant {...props} open={false} />);
  expect(screen.queryByRole("heading")).not.toBeInTheDocument();
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  const expand = screen.getByRole("button", { name: "Expand Voice Assistant" });
  expect(expand).toHaveTextContent(/^$/);
  expect(expand.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  view.rerender(<Assistant {...props} open />);
  expect(screen.getByRole("heading", { name: "Agent" })).toBeVisible();
  expect(screen.getByRole("status")).toHaveTextContent("Ready");
});
