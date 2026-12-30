import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "./App";
import { setCsrf } from "./auth/api";

const capturedClientActions: Array<{
  name: string;
  handler: (params: Record<string, unknown>) => unknown;
}> = [];

vi.mock("@vauxr/sdk", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@vauxr/sdk")>();
  return {
    ...actual,
    VauxrClient: class MockVauxrClient extends actual.VauxrClient {
      constructor(options: ConstructorParameters<typeof actual.VauxrClient>[0]) {
        super(options);
        capturedClientActions.length = 0;
        if (options?.clientActions) {
          for (const action of options.clientActions) {
            capturedClientActions.push({
              name: action.name,
              handler: action.handler as (params: Record<string, unknown>) => unknown,
            });
          }
        }
      }
    },
  };
});

vi.mock("./auth/browser", () => ({ retireBrowser: vi.fn(async () => {}) }));
vi.mock("./components/AgentsPanel", () => ({ default: () => <div>AgentsPanelStub</div> }));
vi.mock("./components/HumansPanel", () => ({ default: () => <div>HumansPanelStub</div> }));
vi.mock("./components/DevicesPanel", () => ({ default: () => <div>DevicesPanelStub</div> }));
vi.mock("./components/ProviderSettings", () => ({
  VoiceProviders: ({ kind }: { kind: string }) => <div>VoiceProviders:{kind}</div>,
  ModelProviders: () => <div>ModelProvidersStub</div>,
}));
vi.mock("./components/PluginsPanel", () => ({ default: () => <div>PluginsPanelStub</div> }));
vi.mock("./components/WebhooksPanel", () => ({ default: () => <div>WebhooksPanelStub</div> }));
vi.mock("./components/TelemetrySettings", () => ({ default: () => <div>TelemetrySettingsStub</div> }));
vi.mock("./components/GeneralSettingsPanel", () => ({ default: () => <div>GeneralSettingsStub</div> }));
vi.mock("./components/IntegrationEnrollment", () => ({ default: () => <div>IntegrationEnrollmentStub</div> }));

function response(body: object, status = 200) {
  return new Response(JSON.stringify(body), { status });
}

function mockAuthenticatedServer() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string) => {
      if (path === "/api/auth/status")
        return response({ state: "generated", environment_managed: false });
      if (path === "/api/auth/session") return response({ csrf_token: "csrf" });
      if (path === "/api/agents") return response([]);
      return response([]);
    }),
  );
}

beforeEach(() => {
  setCsrf("csrf");
  capturedClientActions.length = 0;
  window.history.replaceState(null, "", "/");
  for (const name of ["sessionStorage", "localStorage"]) {
    const values = new Map<string, string>();
    vi.stubGlobal(name, {
      getItem: (k: string) => values.get(k) ?? null,
      setItem: (k: string, v: string) => values.set(k, v),
      removeItem: (k: string) => values.delete(k),
      clear: () => values.clear(),
      get length() {
        return values.size;
      },
    });
  }
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  Element.prototype.scrollIntoView = vi.fn();
  mockAuthenticatedServer();
});

afterEach(() => {
  window.history.replaceState(null, "", "/");
  vi.restoreAllMocks();
});

describe("URL navigation persistence", () => {
  it("loads initial top-level page from URL hash (#/devices)", async () => {
    window.history.replaceState(null, "", "/?invite=123#/devices");
    render(<App />);
    expect(await screen.findByText("DevicesPanelStub")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Devices", level: 1 })).toBeInTheDocument();
    expect(window.location.search).toBe("?invite=123");
    expect(window.location.hash).toBe("#/devices");
  });

  it("loads initial Settings subsection from URL hash (#/settings/plugins and #/settings/models)", async () => {
    window.history.replaceState(null, "", "/#/settings/plugins");
    const first = render(<App />);
    expect(await screen.findByText("PluginsPanelStub")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Settings", level: 1 })).toBeInTheDocument();
    first.unmount();

    window.history.replaceState(null, "", "/#/settings/models");
    render(<App />);
    expect(await screen.findByText("ModelProvidersStub")).toBeInTheDocument();
  });

  it("falls back safely to default page and Settings section on unknown or malformed hashes", async () => {
    window.history.replaceState(null, "", "/#/not-a-real-page");
    const first = render(<App />);
    expect(await screen.findByText("AgentsPanelStub")).toBeInTheDocument();
    first.unmount();

    window.history.replaceState(null, "", "/#/settings/not-a-real-section");
    render(<App />);
    expect(await screen.findByText("VoiceProviders:stt")).toBeInTheDocument();
  });

  it("updates URL hash when switching top-level pages and Settings subsections while preserving query params", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/?claim=keep-me");
    render(<App />);
    expect(await screen.findByText("AgentsPanelStub")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Humans", exact: true }));
    expect(await screen.findByText("HumansPanelStub")).toBeInTheDocument();
    expect(window.location.hash).toBe("#/humans");
    expect(window.location.search).toBe("?claim=keep-me");

    await user.click(screen.getByRole("button", { name: "Settings", exact: true }));
    expect(await screen.findByText("VoiceProviders:stt")).toBeInTheDocument();
    expect(window.location.hash).toBe("#/settings/stt");
    expect(window.location.search).toBe("?claim=keep-me");

    await user.click(screen.getByRole("button", { name: /^Plugins/ }));
    expect(await screen.findByText("PluginsPanelStub")).toBeInTheDocument();
    expect(window.location.hash).toBe("#/settings/plugins");
    expect(window.location.search).toBe("?claim=keep-me");

    await user.click(screen.getByRole("button", { name: /^Model providers/ }));
    expect(await screen.findByText("ModelProvidersStub")).toBeInTheDocument();
    expect(window.location.hash).toBe("#/settings/models");
  });

  it("responds to browser hashchange and popstate (Back/Forward)", async () => {
    render(<App />);
    expect(await screen.findByText("AgentsPanelStub")).toBeInTheDocument();

    act(() => {
      window.history.pushState(null, "", "/#/settings/webhooks");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(await screen.findByText("WebhooksPanelStub")).toBeInTheDocument();

    act(() => {
      window.history.replaceState(null, "", "/#/devices");
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(await screen.findByText("DevicesPanelStub")).toBeInTheDocument();

    act(() => {
      window.history.replaceState(null, "", "/#/settings/privacy");
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(await screen.findByText("TelemetrySettingsStub")).toBeInTheDocument();
  });

  it("keeps ui.navigate client action in sync with URL hash and active view", async () => {
    render(<App />);
    expect(await screen.findByText("AgentsPanelStub")).toBeInTheDocument();

    const navigateAction = capturedClientActions.find((a) => a.name === "ui.navigate");
    expect(navigateAction).toBeDefined();

    act(() => {
      expect(navigateAction!.handler({ view: "plugins" })).toEqual({
        status: "ok",
        data: { view: "plugins" },
      });
    });
    await waitFor(() => {
      expect(screen.getByText("PluginsPanelStub")).toBeInTheDocument();
    });
    expect(window.location.hash).toBe("#/settings/plugins");

    act(() => {
      expect(navigateAction!.handler({ view: "devices" })).toEqual({
        status: "ok",
        data: { view: "devices" },
      });
    });
    await waitFor(() => {
      expect(screen.getByText("DevicesPanelStub")).toBeInTheDocument();
    });
    expect(window.location.hash).toBe("#/devices");

    act(() => {
      expect(navigateAction!.handler({ view: "webhooks" })).toEqual({
        status: "ok",
        data: { view: "webhooks" },
      });
    });
    await waitFor(() => {
      expect(screen.getByText("WebhooksPanelStub")).toBeInTheDocument();
    });
    expect(window.location.hash).toBe("#/settings/webhooks");

    act(() => {
      expect(navigateAction!.handler({ view: "home" })).toEqual({
        status: "ok",
        data: { view: "home" },
      });
    });
    await waitFor(() => {
      expect(screen.getByText("AgentsPanelStub")).toBeInTheDocument();
    });
    expect(window.location.hash).toBe("#/agents");
  });
});
