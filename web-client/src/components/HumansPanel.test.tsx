import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import HumansPanel from "./HumansPanel";
import Assistant from "./Assistant";

const mockUsers = [
  {
    id: "usr_1",
    name: "Alex",
    created_at: "2026-01-01T00:00:00Z",
    has_voiceprint: true,
    sample_count: 4,
  },
  {
    id: "usr_2",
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
      if (url.endsWith("/api/users") && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify(mockUsers), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/users/usr_1") && init?.method === "PATCH") {
        return new Response(
          JSON.stringify({ ...mockUsers[0], name: "Alex R." }),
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

describe("Assistant speaker indicator", () => {
  it("reserves a fixed speaker slot when unknown and displays speaker name when identified", () => {
    const { container, rerender } = render(
      <Assistant
        open
        onOpen={() => {}}
        route="Support"
        state="Idle"
        speaker={null}
        connection={null}
      >
        <div>body</div>
      </Assistant>,
    );

    const slot = container.querySelector(".companion-speaker-slot");
    expect(slot).toBeInTheDocument();
    expect(container.querySelector(".companion-speaker-badge")).not.toBeInTheDocument();

    rerender(
      <Assistant
        open
        onOpen={() => {}}
        route="Support"
        state="Listening"
        speaker={{ id: "usr_1", name: "Alex", confidence: 0.91, sticky: false }}
        connection={null}
      >
        <div>body</div>
      </Assistant>,
    );

    expect(container.querySelector(".companion-speaker-badge")).toBeInTheDocument();
    expect(screen.getByText("Alex")).toBeInTheDocument();
  });
});
