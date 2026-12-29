import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import AppsIntegrationsPanel from "./AppsIntegrationsPanel";
import { ownerFetch, ownerPost } from "../auth/api";

vi.mock("../auth/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../auth/api")>()),
  ownerFetch: vi.fn(),
  ownerPost: vi.fn(),
}));

function jsonResp(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

const disabledConnector = {
  id: "openclaw",
  name: "OpenClaw",
  version: "1.0.0",
  description: "Paired OpenClaw gateway connector.",
  capabilities: ["connector"],
  managed: true,
  enabled: false,
  status: "disabled",
  source: "bundled",
};

const enabledConnector = {
  ...disabledConnector,
  enabled: true,
  status: "enabled",
};

const pairedAgent = {
  id: "int_openclaw_1",
  name: "Living Room OpenClaw",
  type: "openclaw",
  type_label: "OpenClaw · enrolled",
  active: false,
  integration_metadata: {
    framework: "openclaw",
    configuration: "enrolled",
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  const storage = new Map<string, string>();
  vi.stubGlobal("sessionStorage", {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  });
  vi.stubGlobal(
    "confirm",
    vi.fn(() => true),
  );
});

afterEach(() => {
  vi.restoreAllMocks();
});

test("guides user from enabling connector through copy, approval, and connected revocation", async () => {
  const user = userEvent.setup();
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });

  let connector = { ...disabledConnector };
  let agents: typeof pairedAgent[] = [];
  const pendingRequest = {
    request_id: "a".repeat(32),
    agent_id: pairedAgent.id,
    origin: "http://localhost",
    server_id: "b".repeat(32),
    display_name: pairedAgent.name,
    state: "pending",
    expires_at: Math.floor(Date.now() / 1000) + 300,
  };

  vi.mocked(ownerFetch).mockImplementation(async (path, init) => {
    if (path === "/api/plugins" && (!init?.method || init.method === "GET")) {
      return jsonResp([connector]);
    }
    if (path === "/api/plugins/openclaw" && init?.method === "PATCH") {
      connector = { ...enabledConnector };
      return jsonResp(connector);
    }
    if (path === "/api/agents") {
      return jsonResp(agents);
    }
    return jsonResp({}, 404);
  });

  vi.mocked(ownerPost).mockImplementation(async (path, body = {}) => {
    if (path === "/api/integrations/v1/list") {
      return { requests: agents.length ? [] : [pendingRequest] };
    }
    if (path === "/api/integrations/v1/approve") {
      agents = [pairedAgent];
      return { ok: true };
    }
    if (path === "/api/lifecycle/v1/revoke") {
      return { ...body, action: "revoke", state: "revoked" };
    }
    throw new Error(`Unexpected POST ${path}`);
  });

  const onNavigate = vi.fn();
  render(<AppsIntegrationsPanel onNavigate={onNavigate} />);

  // Step 1: Connector starts disabled and can be enabled directly in place.
  const step1 = await screen.findByRole("region", {
    name: "Step 1: Connector readiness",
  });
  expect(await within(step1).findByText("Action needed")).toBeInTheDocument();
  await user.click(within(step1).getByRole("button", { name: "Enable OpenClaw" }));
  await within(step1).findByText("OpenClaw connector enabled and ready for pairing.");
  expect(within(step1).getByText("Ready")).toBeInTheDocument();

  // Step 2: Copy install command and approve pending request.
  const step2 = screen.getByRole("region", {
    name: "Step 2: Pair external runtime",
  });
  await user.click(within(step2).getByRole("button", { name: "Copy command" }));
  expect(writeText).toHaveBeenCalledWith(
    "openclaw plugins install clawhub:@vauxr/openclaw",
  );
  await within(step2).findByRole("button", { name: "Copied" });

  await user.click(
    within(step2).getByRole("button", { name: "Refresh integration requests" }),
  );
  const codeInput = await within(step2).findByLabelText(
    "Integration matching code",
  );
  await user.type(codeInput, "ABCDEF12");
  await user.click(within(step2).getByRole("checkbox"));
  await user.click(
    within(step2).getByRole("button", { name: "Approve matching integration" }),
  );

  // Step 3: Connected integration appears and supports inline revoke + Access & security link.
  const step3 = screen.getByRole("region", {
    name: "Step 3: Connected integrations",
  });
  await within(step3).findByText("Living Room OpenClaw");
  expect(within(step3).getByText("Paired")).toBeInTheDocument();

  await user.click(within(step3).getByRole("button", { name: "Revoke access" }));
  await waitFor(() =>
    expect(ownerPost).toHaveBeenCalledWith(
      "/api/lifecycle/v1/revoke",
      expect.objectContaining({
        role: "integration",
        subject: pairedAgent.id,
      }),
    ),
  );
  await within(step3).findByText(/Last revoke: revoked/);

  await user.click(
    within(step3).getByRole("button", { name: "Open Access & security" }),
  );
  expect(onNavigate).toHaveBeenCalledWith("security");
});

test("supports rotating and revoking a known offline integration by ID", async () => {
  const user = userEvent.setup();
  vi.mocked(ownerFetch).mockImplementation(async (path) => {
    if (path === "/api/plugins") return jsonResp([enabledConnector]);
    if (path === "/api/agents") return jsonResp([]);
    return jsonResp({}, 404);
  });
  vi.mocked(ownerPost).mockImplementation(async (path, body = {}) => {
    if (path === "/api/integrations/v1/list") return { requests: [] };
    if (path === "/api/lifecycle/v1/rotate") {
      return { ...body, action: "rotate", state: "queued" };
    }
    if (path === "/api/lifecycle/v1/revoke") {
      return { ...body, action: "revoke", state: "revoked" };
    }
    throw new Error(`Unexpected POST ${path}`);
  });

  render(<AppsIntegrationsPanel />);
  const step3 = await screen.findByRole("region", {
    name: "Step 3: Connected integrations",
  });

  await user.click(within(step3).getByText("Manage offline integration by ID"));
  const offlineInput = within(step3).getByLabelText("Offline integration ID");
  const rotateBtn = within(step3).getByRole("button", {
    name: "Rotate offline integration",
  });
  const revokeBtn = within(step3).getByRole("button", {
    name: "Revoke offline integration",
  });
  expect(rotateBtn).toBeDisabled();
  expect(revokeBtn).toBeDisabled();

  await user.type(offlineInput, "int_offline_42");
  await user.click(rotateBtn);
  await waitFor(() =>
    expect(ownerPost).toHaveBeenCalledWith(
      "/api/lifecycle/v1/rotate",
      expect.objectContaining({
        role: "integration",
        subject: "int_offline_42",
      }),
    ),
  );
  await within(step3).findByText(/Last rotate: queued/);

  await user.click(revokeBtn);
  await waitFor(() =>
    expect(ownerPost).toHaveBeenCalledWith(
      "/api/lifecycle/v1/revoke",
      expect.objectContaining({
        role: "integration",
        subject: "int_offline_42",
      }),
    ),
  );
  await within(step3).findByText(/Last revoke: revoked/);
});
