import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Sidebar from "./Sidebar";

describe("Sidebar", () => {
  function renderSidebar(
    overrides: Partial<React.ComponentProps<typeof Sidebar>> = {},
  ) {
    const onSelect = vi.fn();
    const props = {
      active: "agents" as const,
      onSelect,
      connectionState: "disconnected" as const,
      deviceId: "",
      ...overrides,
    };
    render(<Sidebar {...props} />);
    return { onSelect };
  }

  it("renders the chiseled Vauxr wordmark heading and monospace tagline", () => {
    renderSidebar();
    const heading = screen.getByRole("heading", { level: 1, name: "Vauxr" });
    expect(heading).toBeInTheDocument();
    const svg = heading.querySelector("svg.sidebar-wordmark");
    expect(svg).toBeInTheDocument();
    expect(svg).toHaveAttribute("aria-hidden", "true");
    expect(svg?.querySelectorAll(".sidebar-wordmark-shadow path")).toHaveLength(5);
    expect(svg?.querySelectorAll(".sidebar-wordmark-face path")).toHaveLength(5);
    expect(screen.getByText("open-source voice gateway")).toBeInTheDocument();
  });

  it("renders the four management destinations with Humans below Agents", () => {
    renderSidebar();
    expect(
      screen.queryByRole("button", { name: /^connection$/i }),
    ).not.toBeInTheDocument();
    const agents = screen.getByRole("button", { name: /agents/i });
    const humans = screen.getByRole("button", { name: /humans/i });
    const devices = screen.getByRole("button", { name: /devices/i });
    const settings = screen.getByRole("button", { name: /settings/i });
    expect(agents).toBeInTheDocument();
    expect(humans).toBeInTheDocument();
    expect(devices).toBeInTheDocument();
    expect(settings).toBeInTheDocument();
    expect(agents.compareDocumentPosition(humans) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(humans.compareDocumentPosition(devices) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("does not render an 'HTTP API' nav entry", () => {
    renderSidebar();
    expect(
      screen.queryByRole("button", { name: /http api/i }),
    ).not.toBeInTheDocument();
  });

  it("marks the active item with aria-current=page", () => {
    renderSidebar({ active: "agents" });
    const agents = screen.getByRole("button", { name: /agents/i });
    expect(agents).toHaveAttribute("aria-current", "page");

    const connection = screen.getByRole("button", { name: /devices/i });
    expect(connection).not.toHaveAttribute("aria-current");
  });

  it("calls onSelect with the section id when a nav item is clicked", async () => {
    const user = userEvent.setup();
    const { onSelect } = renderSidebar();

    await user.click(screen.getByRole("button", { name: /devices/i }));
    expect(onSelect).toHaveBeenCalledWith("devices");

    await user.click(screen.getByRole("button", { name: /settings/i }));
    expect(onSelect).toHaveBeenCalledWith("settings");
  });

  it("shows 'Disconnected' pill when state is disconnected", () => {
    renderSidebar({ connectionState: "disconnected" });
    expect(screen.getByText(/disconnected/i)).toBeInTheDocument();
    expect(screen.queryByText("test-device")).not.toBeInTheDocument();
  });

  it("shows 'Connected' pill and device id when state is connected", () => {
    renderSidebar({ connectionState: "connected", deviceId: "test-device" });
    expect(screen.getByText(/^connected$/i)).toBeInTheDocument();
    expect(screen.getByText("test-device")).toBeInTheDocument();
  });

  it("treats listening/processing/speaking as connected for the pill", () => {
    for (const state of ["listening", "processing", "speaking"] as const) {
      const { unmount } = render(
        <Sidebar
          active="agents"
          onSelect={() => {}}
          connectionState={state}
          deviceId="dev"
        />,
      );
      expect(screen.getByText(/^connected$/i)).toBeInTheDocument();
      unmount();
    }
  });

  it("opens the browser connection dialog when the status pill is clicked", async () => {
    const user = userEvent.setup();
    const onOpenConnection = vi.fn();
    renderSidebar({ connectionState: "disconnected", onOpenConnection });
    const pill = screen.getByRole("button", { name: /^disconnected$/i });
    expect(pill).toHaveAttribute("aria-haspopup", "dialog");
    await user.click(pill);
    expect(onOpenConnection).toHaveBeenCalledTimes(1);
  });

  it("shows an error indicator on the status pill when connectionError is set", () => {
    renderSidebar({
      connectionState: "disconnected",
      connectionError: "Auto re-enrollment failed",
    });
    const pill = screen.getByRole("button", { name: /disconnected.*connection error/i });
    expect(pill).toHaveClass("connection-status-error");
    expect(pill).toHaveAttribute("title", "Browser connection error: Auto re-enrollment failed");
  });
});
