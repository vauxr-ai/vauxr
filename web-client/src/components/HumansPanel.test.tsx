import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import HumansPanel from "./HumansPanel";
import Assistant from "./Assistant";

const mockHumans = [
  {
    id: "hum_1",
    name: "Alex",
    created_at: "2026-01-01T00:00:00Z",
    has_voiceprint: true,
    sample_count: 4,
  },
  {
    id: "hum_2",
    name: "Sam",
    created_at: "2026-01-02T00:00:00Z",
    has_voiceprint: false,
    sample_count: 0,
  },
];

describe("HumansPanel", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders humans list with voiceprint status and inline rename", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/humans") && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify(mockHumans), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/humans/hum_1") && init?.method === "PATCH") {
        return new Response(
          JSON.stringify({ ...mockHumans[0], name: "Alex R." }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 404 });
    });

    const user = userEvent.setup();
    render(<HumansPanel />);

    expect(await screen.findByText("Alex")).toBeInTheDocument();
    expect(screen.getByText("Sam")).toBeInTheDocument();
    expect(screen.getByText("Voice enrolled")).toBeInTheDocument();
    expect(screen.getByText("No voiceprint enrolled")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Edit name for Alex" }));
    const input = screen.getByLabelText("Human name");
    await user.clear(input);
    await user.type(input, "Alex R.");
    await user.click(screen.getByRole("button", { name: "Save name" }));

    await waitFor(() => {
      expect(screen.getByText("Alex R.")).toBeInTheDocument();
    });
    expect(fetchMock).toHaveBeenCalled();
  });

  it("renders empty state when no humans exist", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    render(<HumansPanel />);
    expect(await screen.findByText("No humans yet")).toBeInTheDocument();
  });
});

describe("Assistant human indicator", () => {
  it("reserves a fixed human slot when unknown and displays human name when identified", () => {
    const { container, rerender } = render(
      <Assistant
        open
        onOpen={() => {}}
        route="Support"
        state="Idle"
        human={null}
        connection={null}
      >
        <div>body</div>
      </Assistant>,
    );

    const slot = container.querySelector(".companion-human-slot");
    expect(slot).toBeInTheDocument();
    expect(container.querySelector(".companion-human-badge")).not.toBeInTheDocument();

    rerender(
      <Assistant
        open
        onOpen={() => {}}
        route="Support"
        state="Listening"
        human={{ id: "hum_1", name: "Alex", confidence: 0.91, sticky: false }}
        connection={null}
      >
        <div>body</div>
      </Assistant>,
    );

    expect(container.querySelector(".companion-human-badge")).toBeInTheDocument();
    expect(screen.getByText("Alex")).toBeInTheDocument();
  });
});
