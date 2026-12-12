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
});
