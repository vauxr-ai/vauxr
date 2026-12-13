import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OwnerGate from "./OwnerGate";
import { ownerFetch, setCsrf } from "./api";

vi.mock("./browser", () => ({ retireBrowser: vi.fn(async () => {}) }));

beforeEach(() => {
  setCsrf("");
  vi.useRealTimers();
});

it("renders a quiet blank shell while checking an existing session and mounts children without flashing the gate", async () => {
  let resolveStatus!: (response: Response) => void;
  let resolveSession!: (response: Response) => void;
  const statusPromise = new Promise<Response>((resolve) => { resolveStatus = resolve; });
  const sessionPromise = new Promise<Response>((resolve) => { resolveSession = resolve; });
  const fetcher = vi.fn((path: string) => {
    if (path === "/api/auth/status") return statusPromise;
    if (path === "/api/auth/session") return sessionPromise;
    return Promise.resolve(Response.json({}));
  });
  vi.stubGlobal("fetch", fetcher);

  const { container } = render(<OwnerGate><main>Administration</main></OwnerGate>);

  // Both status and session are fetched in parallel on mount.
  expect(fetcher).toHaveBeenCalledWith("/api/auth/status", expect.anything());
  expect(fetcher).toHaveBeenCalledWith("/api/auth/session", expect.anything());

  // While initializing, neither the gate card/form nor the Marianne artwork is rendered.
  expect(container.querySelector(".owner-gate-boot")).toBeInTheDocument();
  expect(container.querySelector(".owner-gate-frame")).not.toBeInTheDocument();
  expect(container.querySelector("img")).not.toBeInTheDocument();
  expect(screen.queryByRole("heading")).not.toBeInTheDocument();
  expect(screen.queryByRole("main")).not.toBeInTheDocument();

  await act(async () => {
    resolveStatus(Response.json({ state: "generated", environment_managed: false }));
    resolveSession(Response.json({ csrf_token: "valid-csrf" }));
    await Promise.all([statusPromise, sessionPromise]);
  });

  // Valid session mounts children directly without showing the gate.
  expect(screen.getByRole("main")).toHaveTextContent("Administration");
  expect(container.querySelector(".owner-gate-frame")).not.toBeInTheDocument();
  expect(container.querySelector("img")).not.toBeInTheDocument();
});

it.each(["broadcast", "expiry", "login"])("ignores delayed success after %s logout/expiry", async (mode) => {
  setCsrf("");
  let deliver: (() => void) | undefined;
  vi.stubGlobal("BroadcastChannel", class {
    set onmessage(callback: () => void) { deliver = callback; }
    close() {}
  });
  let release!: (response: Response) => void;
  const delayed = new Promise<Response>((resolve) => { release = resolve; });
  const fetcher = vi.fn(async (path: string) => {
    if (path.endsWith("status")) return Response.json({ state: "generated", environment_managed: false });
    if (path.endsWith("session")) return mode === "login" ? Response.json({}, { status: 401 }) : delayed;
    if (path.endsWith("login")) return delayed;
    return Response.json({});
  });
  vi.stubGlobal("fetch", fetcher);
  render(<OwnerGate><main>Administration</main></OwnerGate>);
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith("/api/auth/session", expect.anything()));
  if (mode === "login") {
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Operator token"), "test-token");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
  }
  act(() => {
    if (mode === "expiry") window.dispatchEvent(new Event("owner-expired"));
    else deliver!();
  });
  await act(async () => { release(Response.json({ csrf_token: "stale" })); await delayed; });
  expect(screen.queryByRole("main")).not.toBeInTheDocument();
  await ownerFetch("/api/devices");
  const init = fetcher.mock.calls.at(-1) as unknown as [string, RequestInit];
  expect(new Headers(init[1].headers).has("X-CSRF-Token")).toBe(false);
});

it("unclaimed state shows vauxr owner claim, Setup guide link, and submits claim on Enter (never login)", async () => {
  const fetcher = vi.fn(async (path: string) => {
    if (path === "/api/auth/status") return Response.json({ state: "unclaimed", environment_managed: false });
    if (path === "/api/auth/session") return Response.json({}, { status: 401 });
    if (path === "/api/auth/claim") {
      return Response.json({
        operator_token: "vx_op_generated_once",
        save_acknowledgement: "ack-1",
      });
    }
    return Response.json({});
  });
  vi.stubGlobal("fetch", fetcher);

  const user = userEvent.setup();
  render(<OwnerGate><main>Administration</main></OwnerGate>);

  await screen.findByRole("heading", { name: "Welcome to Vauxr" });
  expect(screen.getByText("vauxr owner claim")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Copy vauxr owner claim command" })).toBeInTheDocument();

  const guideLink = screen.getByRole("link", { name: /Setup guide/ });
  expect(guideLink).toHaveAttribute("href", "https://vauxr.ai/docs/start");
  expect(guideLink).toHaveAttribute("target", "_blank");
  expect(guideLink).toHaveAttribute("rel", "noreferrer");

  const input = screen.getByLabelText("Console claim code");
  await user.type(input, "my-claim-code{Enter}");

  await screen.findByText("vx_op_generated_once");
  expect(fetcher).toHaveBeenCalledWith(
    "/api/auth/claim",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ code: "my-claim-code" }),
    }),
  );
  expect(fetcher.mock.calls.some(([path]) => path === "/api/auth/login")).toBe(false);
});

it("claimed state submits login on Enter and reveals Lost access recovery flow", async () => {
  const fetcher = vi.fn(async (path: string) => {
    if (path === "/api/auth/status") return Response.json({ state: "generated", environment_managed: false });
    if (path === "/api/auth/session") return Response.json({}, { status: 401 });
    if (path === "/api/auth/login") return Response.json({ csrf_token: "csrf-ok" });
    if (path === "/api/auth/claim") {
      return Response.json({
        operator_token: "vx_op_recovered",
        save_acknowledgement: "ack-recover",
      });
    }
    return Response.json({});
  });
  vi.stubGlobal("fetch", fetcher);

  const user = userEvent.setup();
  render(<OwnerGate><main>Administration</main></OwnerGate>);

  await screen.findByRole("heading", { name: "Sign in to Vauxr" });

  // Open Lost access? disclosure and verify recovery command + Enter -> /api/auth/claim
  const toggle = screen.getByRole("button", { name: "Lost access?" });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  await user.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText("vauxr owner recover")).toBeInTheDocument();

  await user.type(screen.getByLabelText("Recovery code"), "recover-123{Enter}");
  await screen.findByText("vx_op_recovered");
  expect(fetcher).toHaveBeenCalledWith(
    "/api/auth/claim",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ code: "recover-123" }),
    }),
  );

  // Discard pending token and sign in with Enter -> /api/auth/login
  await user.click(screen.getByRole("button", { name: "Discard" }));
  const tokenInput = await screen.findByLabelText("Operator token");
  await user.type(tokenInput, "vx_op_saved_token{Enter}");
  await screen.findByRole("main");
  expect(fetcher).toHaveBeenCalledWith(
    "/api/auth/login",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ operator_token: "vx_op_saved_token" }),
    }),
  );
});

it("surfaces actionable server error messages instead of generic boilerplate", async () => {
  const fetcher = vi.fn(async (path: string) => {
    if (path === "/api/auth/status") return Response.json({ state: "unclaimed", environment_managed: false });
    if (path === "/api/auth/session") return Response.json({}, { status: 401 });
    if (path === "/api/auth/claim") {
      return Response.json({ error: "invalid_claim" }, { status: 400 });
    }
    return Response.json({});
  });
  vi.stubGlobal("fetch", fetcher);

  const user = userEvent.setup();
  render(<OwnerGate><main>Administration</main></OwnerGate>);

  await user.type(await screen.findByLabelText("Console claim code"), "bad-code{Enter}");
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent(/Console claim code is invalid or no longer active/i);
  expect(alert).not.toHaveTextContent(/Request failed (400)/);
});

it("keeps the token save step open without a client-side expiry timer", async () => {
  vi.useFakeTimers();
  const fetcher = vi.fn(async (path: string) => {
    if (path === "/api/auth/status") return Response.json({ state: "unclaimed", environment_managed: false });
    if (path === "/api/auth/session") return Response.json({}, { status: 401 });
    if (path === "/api/auth/claim") {
      return Response.json({
        operator_token: "vx_op_no_expiry",
        save_acknowledgement: "ack-open",
      });
    }
    return Response.json({});
  });
  vi.stubGlobal("fetch", fetcher);

  render(<OwnerGate><main>Administration</main></OwnerGate>);
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });

  const input = screen.getByLabelText("Console claim code");
  fireEvent.change(input, { target: { value: "fresh-code" } });
  fireEvent.submit(input.closest("form")!);

  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });

  expect(screen.getByText("vx_op_no_expiry")).toBeInTheDocument();
  expect(screen.queryByText(/Valid for/i)).not.toBeInTheDocument();

  // Remains open well past 15+ minutes until confirmed or discarded
  act(() => {
    vi.advanceTimersByTime(3_600_000);
  });
  expect(screen.getByText("vx_op_no_expiry")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
