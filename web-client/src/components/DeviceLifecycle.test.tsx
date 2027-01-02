import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import AddDeviceModal from "./AddDeviceModal";
import {
  CredentialUpdatesBox,
  DeviceCredentialControls,
  useDeviceLifecycle,
} from "./DeviceCredentials";
import GeneralSettingsPanel from "./GeneralSettingsPanel";
import { ApiError, ownerPost } from "../auth/api";

vi.mock("../auth/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../auth/api")>()),
  ownerPost: vi.fn(),
}));

function LifecycleHarness({ deviceId = "device-1" }: { deviceId?: string }) {
  const lifecycle = useDeviceLifecycle();
  return (
    <div>
      <CredentialUpdatesBox
        operations={lifecycle.operations}
        busy={lifecycle.busy}
        error={lifecycle.error}
        onOperate={lifecycle.operate}
        onRefreshStatus={lifecycle.refreshOperationStatus}
        onDismiss={lifecycle.dismissOperation}
      />
      <DeviceCredentialControls
        deviceId={deviceId}
        busy={lifecycle.busy}
        onOperate={lifecycle.operate}
      />
    </div>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(HTMLDialogElement.prototype, "showModal").mockImplementation(
    function (this: HTMLDialogElement) {
      this.open = true;
    },
  );
  vi.spyOn(HTMLDialogElement.prototype, "close").mockImplementation(function (
    this: HTMLDialogElement,
  ) {
    this.open = false;
  });
  const values = new Map<string, string>();
  vi.stubGlobal("sessionStorage", {
    getItem: (k: string) => values.get(k) ?? null,
    setItem: (k: string, v: string) => values.set(k, v),
  });
  vi.stubGlobal(
    "confirm",
    vi.fn(() => true),
  );
});

afterEach(() => {
  vi.restoreAllMocks();
});

it("retains device revoke ID before a possibly committed error and retries that same operation", async () => {
  const operations: object[] = [];
  let attempts = 0;
  vi.mocked(ownerPost).mockImplementation(async (path, body = {}) => {
    if (path.endsWith("/revoke")) {
      operations.push(body);
      expect(
        JSON.parse(sessionStorage.getItem("vauxr-operations")!)[0].operation_id,
      ).toBe((body as { operation_id: string }).operation_id);
      if (attempts++ === 0)
        throw new Error(
          "Request failed (503). Refresh status before retrying.",
        );
      return { ...body, action: "revoke", state: "revoked" };
    }
    throw new Error("Unexpected endpoint");
  });
  const user = userEvent.setup();
  render(<LifecycleHarness />);
  await user.click(await screen.findByText("revoke device"));
  await screen.findByRole("alert");
  expect(screen.getByText(/status unknown/)).toBeInTheDocument();
  await user.click(screen.getByText("Retry same operation"));
  await screen.findByText(
    "Access revoked. Re-pair required; configuration retained.",
  );
  expect(operations).toHaveLength(2);
  expect(operations[0]).toEqual(operations[1]);
  expect(operations[0]).toMatchObject({
    role: "device",
    subject: "device-1",
  });
});

it("keeps the operation identity through partial status replies and never treats delivery as save", async () => {
  const writes: object[] = [];
  vi.mocked(ownerPost).mockImplementation(async (path, body = {}) => {
    if (path.endsWith("/rotate")) {
      writes.push(body);
      throw new Error("Lost response");
    }
    if (path.endsWith("/status")) {
      return {
        operation_id: (body as { operation_id: string }).operation_id,
        state: "delivered",
      };
    }
    throw new Error("Unexpected endpoint");
  });
  const user = userEvent.setup();
  render(<LifecycleHarness />);
  await user.click(await screen.findByText("rotate device"));
  await screen.findByRole("alert");
  await user.click(
    screen.getByRole("button", { name: "Refresh status", exact: true }),
  );
  await screen.findByText(
    "Delivery attempted; durable save has NOT been acknowledged.",
  );
  await user.click(screen.getByText("Retry same operation"));
  await screen.findByRole("alert");
  expect(writes).toHaveLength(2);
  expect(writes[1]).toEqual(writes[0]);
  expect(writes[1]).toMatchObject({ role: "device", subject: "device-1" });
});

it("hides the Credential updates infobox when empty and shows it with heading once an operation starts", async () => {
  vi.mocked(ownerPost).mockImplementation(async (path, body = {}) => {
    if (path.endsWith("/rotate")) {
      return { ...body, action: "rotate", state: "queued" };
    }
    throw new Error("Unexpected endpoint");
  });
  const user = userEvent.setup();
  render(<LifecycleHarness deviceId="device_offline_99" />);
  expect(
    screen.queryByRole("region", { name: "Credential updates" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(/Known offline device identity/i),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(/Retained operations in this tab/i),
  ).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "rotate device" }));
  const box = await screen.findByRole("region", { name: "Credential updates" });
  expect(box).toHaveTextContent("Credential updates (1)");
  expect(box).toHaveTextContent("Queued; may be offline. No replacement saved.");
  expect(ownerPost).toHaveBeenCalledWith(
    "/api/lifecycle/v1/rotate",
    expect.objectContaining({ role: "device", subject: "device_offline_99" }),
  );
});

it("dismisses a retained credential operation from sessionStorage and hides the infobox when empty", async () => {
  vi.mocked(ownerPost).mockImplementation(async (path, body = {}) => {
    if (path.endsWith("/rotate")) {
      return { ...body, action: "rotate", state: "queued" };
    }
    throw new Error("Unexpected endpoint");
  });
  const user = userEvent.setup();
  render(<LifecycleHarness deviceId="device_stale_1" />);
  await user.click(screen.getByRole("button", { name: "rotate device" }));
  await screen.findByRole("region", { name: "Credential updates" });
  expect(JSON.parse(sessionStorage.getItem("vauxr-operations") || "[]")).toHaveLength(1);

  await user.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(
    screen.queryByRole("region", { name: "Credential updates" }),
  ).not.toBeInTheDocument();
  expect(JSON.parse(sessionStorage.getItem("vauxr-operations") || "[]")).toEqual([]);
});

it("shows expired pairing as terminal in the guided Add Device modal and never infers consent from its name", async () => {
  vi.mocked(ownerPost).mockResolvedValue({
    requests: [
      {
        request_id: "r",
        device_id: "d",
        kind: "physical",
        display_name: "Speaker",
        status: "ready",
        expires_at: 1,
      },
    ],
  });
  const user = userEvent.setup();
  render(
    <AddDeviceModal returnFocus={createRef<HTMLElement>()} onClose={vi.fn()} />,
  );
  await waitFor(() =>
    expect(screen.getByText(/Request r · expired/)).toBeInTheDocument(),
  );
  await user.click(screen.getByRole("button", { name: "Continue" }));
  expect(
    screen.queryByLabelText("Spoken four-digit code"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Approve matching speaker" }),
  ).not.toBeInTheDocument();
});

it("guides through steps 1-3, accepts the code once, initiates then approves, and confirms pairing", async () => {
  const calls: string[] = [];
  const onPaired = vi.fn();
  vi.mocked(ownerPost).mockImplementation(async (path, body = {}) => {
    if (path.endsWith("/list")) {
      return {
        requests: [
          {
            request_id: "r",
            device_id: "d",
            display_name: "Speaker",
            kind: "physical",
            status: calls.length ? "approved" : "ready",
            expires_at: Date.now() / 1000 + 300,
          },
        ],
      };
    }
    calls.push(path);
    expect(body).toEqual({ request_id: "r", code: "0012" });
    return {};
  });
  const user = userEvent.setup();
  render(
    <AddDeviceModal
      returnFocus={createRef<HTMLElement>()}
      onClose={vi.fn()}
      onPaired={onPaired}
    />,
  );
  await screen.findByText(/Speaker — d/);
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await user.type(await screen.findByLabelText("Spoken four-digit code"), "0012");
  await user.click(screen.getByRole("checkbox"));
  await user.click(screen.getByRole("button", { name: "Approve matching speaker" }));
  await waitFor(() =>
    expect(calls).toEqual([
      "/api/enrollment/v1/initiate",
      "/api/enrollment/v1/approve",
    ]),
  );
  await screen.findByText(/pairing was approved/i);
  expect(onPaired).toHaveBeenCalledTimes(1);
});

it("does not approve after initiation fails or retain the entered code", async () => {
  vi.mocked(ownerPost).mockImplementation(async (path) => {
    if (path.endsWith("/list")) {
      return {
        requests: [
          {
            request_id: "r",
            device_id: "d",
            display_name: "Speaker",
            kind: "physical",
            status: "ready",
            expires_at: Date.now() / 1000 + 300,
          },
        ],
      };
    }
    throw new Error("Pairing request expired");
  });
  const user = userEvent.setup();
  render(
    <AddDeviceModal returnFocus={createRef<HTMLElement>()} onClose={vi.fn()} />,
  );
  await screen.findByText(/Speaker — d/);
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await user.type(await screen.findByLabelText("Spoken four-digit code"), "0012");
  await user.click(screen.getByRole("checkbox"));
  await user.click(screen.getByRole("button", { name: "Approve matching speaker" }));
  await screen.findByText("Pairing request expired");
  expect(screen.getByLabelText("Spoken four-digit code")).toHaveValue("");
  expect(
    vi.mocked(ownerPost).mock.calls.filter(([path]) => path.endsWith("/approve")),
  ).toHaveLength(0);
});

it.each(["approval", "initiation response", "approval and refresh"])(
  "reconciles pairing status and retries after a failed %s",
  async (failure) => {
    let status = "ready";
    let failed = false;
    let refreshFailed = false;
    const calls: string[] = [];
    vi.mocked(ownerPost).mockImplementation(async (path, body = {}) => {
      if (path.endsWith("/list")) {
        if (failure === "approval and refresh" && failed && !refreshFailed) {
          refreshFailed = true;
          throw new Error("Status unavailable");
        }
        return {
          requests: [
            {
              request_id: "r",
              device_id: "d",
              display_name: "Speaker",
              kind: "physical",
              status,
              expires_at: Date.now() / 1000 + 300,
            },
          ],
        };
      }
      calls.push(path);
      expect(body).toEqual({ request_id: "r", code: "0012" });
      if (path.endsWith("/initiate")) {
        if (status !== "ready") throw new Error("Already initiated");
        status = "initiated";
        if (failure === "initiation response" && !failed) {
          failed = true;
          throw new Error("Pairing temporarily unavailable");
        }
      } else if (path.endsWith("/approve")) {
        if (!failed) {
          failed = true;
          throw new Error("Pairing temporarily unavailable");
        }
        status = "approved";
      } else throw new Error("Unexpected endpoint");
      return {};
    });
    const user = userEvent.setup();
    render(
      <AddDeviceModal returnFocus={createRef<HTMLElement>()} onClose={vi.fn()} />,
    );
    await screen.findByText(/Speaker — d/);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    async function approve() {
      await user.type(
        await screen.findByLabelText("Spoken four-digit code"),
        "0012",
      );
      await user.click(screen.getByRole("checkbox"));
      await user.click(
        screen.getByRole("button", { name: "Approve matching speaker" }),
      );
    }
    await approve();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Pairing temporarily unavailable",
    );
    expect(screen.getByLabelText("Spoken four-digit code")).toHaveValue("");
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    await approve();
    await screen.findByText(/pairing was approved/i);
    expect(calls.filter((path) => path.endsWith("/initiate"))).toHaveLength(1);
    expect(status).toBe("approved");
  },
);

it("loads and saves configurable pairing messages in Settings -> General", async () => {
  vi.mocked(ownerPost).mockImplementation(async (path, body = {}) => {
    if (path.endsWith("/prompts"))
      return { intro: "Welcome.", code: "Your code is {code}." };
    if (path.endsWith("/save-prompts")) return body;
    throw new Error("Unexpected endpoint");
  });
  const user = userEvent.setup();
  render(<GeneralSettingsPanel />);
  await user.click(screen.getByText("Edit pairing messages"));
  const intro = await screen.findByLabelText("Welcome message");
  await user.clear(intro);
  await user.type(intro, "Welcome to Vauxr! Press Action when ready.");
  await user.click(screen.getByText("Save pairing messages"));
  await screen.findByRole("status");
  expect(ownerPost).toHaveBeenCalledWith("/api/enrollment/v1/save-prompts", {
    intro: "Welcome to Vauxr! Press Action when ready.",
    code: "Your code is {code}.",
  });
});

it("auto-clears an orphaned operation and error when Refresh status returns 404", async () => {
  sessionStorage.setItem(
    "vauxr-operations",
    JSON.stringify([
      {
        operation_id: "op-orphaned-404",
        role: "device",
        subject: "device-1",
        action: "recover",
      },
    ]),
  );
  vi.mocked(ownerPost).mockRejectedValueOnce(
    new ApiError("Request failed (404).", 404, "not_found", "/api/lifecycle/v1/status"),
  );
  const user = userEvent.setup();
  render(<LifecycleHarness />);

  expect(
    screen.getByText("Pending device credential updates. Check status, retry, or dismiss expired ones."),
  ).toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: "Refresh status", exact: true }),
  );

  await waitFor(() => {
    expect(
      screen.queryByRole("region", { name: "Credential updates" }),
    ).not.toBeInTheDocument();
  });
  expect(JSON.parse(sessionStorage.getItem("vauxr-operations") || "[]")).toEqual([]);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
